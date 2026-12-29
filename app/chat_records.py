"""Чтение диалога, проверка получателей и сохранение ответов."""
import asyncio
import capabilities
import card
import chat_artifacts
import chat_projects
import cleaner_route
import clock
import connections
import mcp_client
import mcp_sections
import mcp_sources
import media
import model_options
import profiles
import sections
import sqlite3
import state
from studio_native import core
import web
from chat_core import TurnIn, _alive, _chat_row, _role
from chat_limits import INTERRUPTED, SCAN_FAILED, STREAMS, log
from connections import Connection
from fastapi import HTTPException


def _chat_out(row) -> dict:
    # protected — сработал защищённый источник MCP: «Интернет» не включить, «Поделиться» и экспорт — 409
    return core.dialog_card(row, row["project_id"] or chat_projects.inbox(row["user_id"]))


def _transcript_consent(chat_id: str, endpoint: tuple, model: str, *, confirmed: bool = False) -> tuple[bool, str | None]:
    """Нужно ли согласие и чей отпечаток сохранить, если отправка последней расшифровки подтверждена."""
    return core.dialog_transcript_consent(state.DB, chat_id, endpoint, model, confirmed)


def _mcp_chat_endpoint(item) -> tuple:
    return "mcp", item["id"], item["url"], mcp_sources.stamp(item["secret_enc"])


def _check_mcp_history(tool, history):
    # compose() forwards user uploads. Assistant documents are download links to generated results.
    refusal = core.turn_history_policy(history, mcp_sections.chat_attachments(tool))
    if refusal == "attachments":
        raise mcp_client.refused("Этот инструмент MCP не принимает вложения диалога")
    if refusal == "cleaner":
        raise mcp_client.refused("Вложения, защищённые Cleaner, нельзя передавать через MCP", "cleaner_forced")


def _needs_web_consent(chat_id: str, consent: "float | None") -> bool:
    """В истории диалога есть вложение из расшифровки новее подтверждения «расшифровка и Exa»
    (`chats.web_consent`; NULL — не было): запросы модели к Exa составлены из всей истории. Согласие модели
    хранится отдельно (`_transcript_consent`). Новая расшифровка требует нового подтверждения для Exa."""
    return core.dialog_new_transcript(state.DB, chat_id, consent) is not None


def _web_consent(chat_id, row, confirmed, now, kinds, mcp_ids):
    if not core.turn_web_consent(state.DB, chat_id, row, confirmed, now, (kinds, mcp_ids), _needs_web_consent):
        raise HTTPException(409, {"code": "external_web", "message": (
            "Запросы из расшифровки могут уйти на MCP-серверы — подтвердите" if mcp_ids
            else "Запросы, составленные из расшифровки, могут уйти во внешний поиск — подтвердите")})


def _chat_connection(user_id: int, conn_id: "int | None") -> "Connection | None":
    """Подключение диалога, видимое учётке; None — не выбрано, удалено или общее закрыто группами доступа
    (access.py). Закрытое выглядит как удалённое, но строка диалога его хранит: доступ вернули — диалог снова на нём."""
    return core.dialog_visible_connection(user_id, conn_id, connections.get, HTTPException)


async def _chat_view(user_id: int, row) -> dict:
    """Диалог для страницы (GET, POST, PATCH одного): ещё `local` — модель диалога локальная
    (sections.is_local), `transcript_consent_free` — получатель с освобождением от подтверждения для нового
    вложения, `external` — в истории есть расшифровка и нужно согласие для следующего хода; `web` — кнопка
    «Интернет» и `web_tools` — виды инструментов, которые она даст на этом подключении (web.tools_for; пусто
    у прямого подключения — там `web` хранится, но не действует, — и без ключа Exa); `proxied` — подключение
    диалога через сервер (страница: нет — кнопки нет, есть без ключа — кнопка выключена с подсказкой);
    `external_web` — следующий ход даст модели Exa при расшифровке в истории без подтверждения (сервер ответил
    бы 409 `external_web`); `thinking` — кнопка «Рассуждение» и `thinking_ok` — действует ли она у модели диалога
    (та же `local`: параметр уходит только ролям `local-*` srvllm через сервер); `dropped` — адрес подключения
    убран из списка (`connections.dropped`: ход ответит 409 `server`); `role` — роль диалога `{id, name}` или None;
    `closed_connection_id` — id подключения, закрытого группами доступа (`connection_id` тогда null, как у удалённого;
    список `GET /api/chats` отдаёт тот же id): «перевести остальные» берёт диалоги этого подключения, а не удалённых."""
    import mcp_files
    item = model_tool = None
    if row["mcp_model_sid"] is not None:
        item, model_tool = await mcp_sections.chat_source(user_id, row["mcp_model_sid"])
        row = _chat_row(user_id, row["id"])
        if item is not None and row["mcp_model_sid"] != item["id"]:
            item = model_tool = None
    conn = _chat_connection(user_id, row["connection_id"])
    providers = sections, connections, mcp_client, mcp_sections, mcp_sources, profiles, web.tools_for
    checks = (_consent_free, _mcp_chat_endpoint, _transcript_consent, _thinking_mode,
              mcp_files.consent_state, _role, _needs_web_consent, HTTPException)
    return core.dialog_model_controls(user_id, row, conn, _chat_out(row), (item, model_tool), providers, checks)


def _thinking_mode(conn, model):
    return core.dialog_reasoning_mode(conn, model, profiles.thinking_mode, model_options.api_id, sections.is_local)


def reasoning_options(conn, model, row, tool=None):
    if conn is None:
        return core.reasoning_options(row, None, mcp_sections.chat_controls(tool)["thinking_ok"], None)
    mode = _thinking_mode(conn, model)
    provider = capabilities.profile(conn) if not mode and profiles.effort_ok(conn) else None
    return core.reasoning_options(row, mode, False, provider)


def _chat_pair(user_id: int, conn_id: "int | None", model: "str | None") -> tuple[Connection, str]:
    """Подключение и модель диалога из раздела «Чат» (sections.resolve): чужое — 404 gone, не
    отмеченная модель — 422, нет умолчания — 409 no_model."""
    return sections.resolve(user_id, "chat", conn_id, (model or "").strip() or None)


def _admit(user_id: int, conn: Connection, model: str, mcp_ids: "str | None" = None) -> None:
    """Допуски подключения до вызова модели — общие для хода и «Сжать сейчас» (история уходит модели в обоих):
    адрес убран из списка — 409 `server`; облачная роль srvllm при принудительном Cleaner — 409 `cleaner_forced`
    (`cleaner_route.refuse_forced`); общее подключение — модель отмечена для учётки (`_chat_pair`, иначе 422)."""
    handlers = connections.dropped, mcp_client, cleaner_route.refuse_forced, _chat_pair
    if not core.dialog_model_admit(user_id, conn, model, mcp_ids, handlers):
        raise HTTPException(409, {"code": "server", "message": sections.unlisted(conn)})


def _consent_free(conn: Connection, model: str) -> bool:
    """Расшифровку можно передать внутреннему API модели или через Cleaner без отдельного подтверждения."""
    return core.dialog_consent_exempt(conn, model, sections.transcript_local_models)


def _mark_routed(conn: Connection, chat_id: str) -> None:
    """История диалога уходит через шлюз Cleaner (`conn.routed`: ход и «Сжать сейчас»): вложения его сообщений
    отмечаются `attachments.cleaner_used` — прежний код при откате не отдаст их внешнему источнику (шаг 79)."""
    if conn.routed:
        core.dialog_route_attachments(state.DB, chat_id)


def _external(conn: Connection) -> HTTPException:
    """409 `external`: история с расшифровкой уйдёт внешней модели без подтверждения."""
    return HTTPException(409, {"code": "external", "message": f"Расшифровка уйдёт во внешний сервис «{conn.name}» — подтвердите"})


def _message_out(row, atts: list, views: dict | None = None, pending: dict | None = None, *, file_step=None) -> dict:
    """Сообщение для страницы; `tools` — шаги «Интернета» без текста для модели (web.public), `reasoning` и
    `reasoning_sec` — рассуждение ответа (у идущего — прочитанное; не было или скрыто — null), `ocr` — ход
    распознавания, которого ждёт идущий ответ (`{page, pages}`; не ждёт — null), `wait` — секунды ожидания карты
    идущим ответом (не ждёт — null), `error` — слова ответа-ошибки (`messages.error`; у строк до шага 35 — только
    «скан не распознан: …» из content). Слова, записанные и в content (скан, хранилище: прежний код читает их
    оттуда), — не текст ответа: тогда content — пустой, модели ответ не уходил. `todo` — план ответа `[{text,
    status}]` (`messages.todo`; не было — null). `pending` — открытые паузы диалога
    (`chat_pending.open_views`): у сообщения с паузой — ключ `pending`, карточка подтверждения или вопроса."""
    task = STREAMS.get(row["id"])
    attachments, steps, live = core.message_parts(row, atts, views, task, file_step, _attachment_out, card.info)
    return core.message_view(row, attachments, steps, pending, _alive(row), live, SCAN_FAILED)


def _attachment_out(a, scans: dict | None = None, sources: set | None = None, rescan: set | None = None,
                    excerpts: set | None = None) -> dict:
    """Вложение сообщения; из расшифровки — ещё `source` (есть ли ещё своя расшифровка: ссылка «к записи»);
    документ, чей скан ещё распознаётся, — `ocr {id}` (знаков у него пока нет; страница опрашивает документ).
    Текст есть — скан кончился: запроса нет. `rescan: true` — скан вложения кончился с нераспознанными
    страницами («Распознать заново», `POST /api/attachments/{id}/ocr`); `excerpts: true` — последний ход отдал
    документ модели выдержками (`knowledge.big_attachments`, «модель видит выдержки»); оба считаются только в GET
    диалога."""
    import ocr
    return core.dialog_attachment_card(state.DB, a, scans, sources, rescan, excerpts, ocr.pending)


def _sane(text: str) -> str:
    """Текст модели без одиночных суррогатов UTF-16 (`\\ud800` в JSON потока): SQLite такой не кодирует, и ответ
    навсегда остался бы `streaming`. Пара суррогатов — свой символ, одиночный — U+FFFD."""
    return core.sane_text(text)


def _sane_strings(obj: dict) -> dict:
    """`object_hook` разбора куска потока: строки объекта — `_sane`."""
    return core.sane_strings(obj)


def _finish(message_id: str, chat_id: str, content: str, status: str, reasoning: "str | None" = None,
            reasoning_sec: "float | None" = None, error: "str | None" = None, *, usage: "dict | None" = None,
            gen_ms: "int | None" = None, total_ms: "int | None" = None, applied_parameters=None) -> bool:
    """Итог идущего ответа (`error` — причина отказа словами; `usage`, `gen_ms`, `total_ms` — токены и время ответа,
    `StreamTask.metrics`); False — он уже сохранён (или удалён)."""
    return core.dialog_finalize(state.DB, chat_id, message_id, (content, status, error), (reasoning, reasoning_sec),
                                (usage, gen_ms, total_ms, applied_parameters), clock.NOW)


async def _finish_answer(uid, message_id, chat_id, content, status, *thought, guard=None, **fields):
    from chat_project_files import ready_attachment_count, store_attachments

    def finish():
        if guard is not None:
            guard()
        return _finish(message_id, chat_id, content, status, *thought, **fields)

    request_text = core.dialog_artifact_source(state.DB, uid, chat_id, message_id, (status, content),
                                               _chat_row, HTTPException)
    if request_text is None:
        return finish()
    rendered = await asyncio.to_thread(chat_artifacts.collect, content, request_text)
    if not rendered:
        return finish()
    try:
        selected = core.dialog_artifact_limit(uid, chat_id, message_id, rendered, chat_artifacts.MAX_FILES,
                                              ready_attachment_count)
        if not selected:
            return finish()
        async with asyncio.timeout(media.SAVE_TIMEOUT_SEC):
            await store_attachments(uid, chat_id, message_id, selected,
                                    limit=chat_artifacts.MAX_FILES, finalize=finish)
    except HTTPException as exc:
        if isinstance(exc.detail, dict) and exc.detail.get("code") in ("state", "gone", "protected"):
            return finish()
        raise
    except (OSError, sqlite3.Error, media.StorageError):
        raise HTTPException(503, {"code": "storage", "message": "Не удалось сохранить файлы ответа."}) from None
    return True


def recover() -> None:
    """После перезапуска потоков сервера нет: их ответы — ошибка с пометкой (ответы браузера идут дальше)."""
    count = core.dialog_recover_streams(state.DB, INTERRUPTED)
    if count:
        log.warning("чат: %d ответов прервано перезапуском", count)


def _turn_receipt(chat_id: str, request_id: str | None, body: TurnIn | None = None) -> dict | None:
    receipt = core.dialog_receipt(state.DB, chat_id, request_id, body, _turn_fingerprint)
    if receipt == "request_conflict":
        raise HTTPException(409, {"code": "request_conflict", "message": "Эта отправка уже содержит другое сообщение"})
    if receipt == "request_gone":
        raise HTTPException(409, {"code": "request_gone", "message": "Ответ этой отправки уже заменён или удалён"})
    return receipt


def _turn_fingerprint(body: TurnIn) -> str:
    # Consent/one-use Cleaner tickets may change before acceptance. No copy of the text is stored.
    return core.sha256_hex(core.turn_signature(body).encode())
