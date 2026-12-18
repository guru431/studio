"""Чтение диалога, проверка получателей и сохранение ответов."""
import asyncio
import card
import chat_artifacts
import chat_projects
import chat_skills
import cleaner_route
import clock
import connections
import hashlib
import json
import mcp_client
import mcp_sections
import mcp_sources
import media
import model_options
import profiles
import sections
import sqlite3
import state
import web
from chat_core import TurnIn, _alive, _chat_row, _role
from chat_limits import INTERRUPTED, SCAN_FAILED, STREAMS, log
from connections import Connection
from fastapi import HTTPException


def _chat_out(row) -> dict:
    # protected — сработал защищённый источник MCP: «Интернет» не включить, «Поделиться» и экспорт — 409
    return {"id": row["id"], "title": row["title"], "connection_id": row["connection_id"], "model": row["model"],
            "updated": row["updated"], "protected": bool(row["protected_used"]), "mcp_model_sid": row["mcp_model_sid"],
            "pinned": bool(row["pinned"]), "project_id": row["project_id"] or chat_projects.inbox(row["user_id"])}


def _transcript_consent(chat_id: str, endpoint: tuple, model: str, *, confirmed: bool = False) -> tuple[bool, str | None]:
    """Нужно ли согласие и чей отпечаток сохранить, если отправка последней расшифровки подтверждена."""
    last = state.DB.execute(
        "SELECT m.created, m.rowid FROM messages m JOIN attachments a ON a.message_id = m.id"
        " WHERE m.chat_id = ? AND a.source_transcript_id IS NOT NULL ORDER BY m.created DESC, m.rowid DESC LIMIT 1",
        (chat_id,)).fetchone()
    if last is None:
        return False, None
    recipient = hashlib.sha256(json.dumps(endpoint).encode()).hexdigest()
    approved = confirmed or state.DB.execute(
        "SELECT 1 FROM messages WHERE chat_id = ? AND role = 'assistant' AND model = ? AND transcript_consent = ?"
        " AND (created, rowid) > (?, ?) LIMIT 1",
        (chat_id, model, recipient, last[0], last[1])).fetchone() is not None
    return not approved, recipient if approved else None


def _mcp_chat_endpoint(item) -> tuple:
    return "mcp", item["id"], item["url"], mcp_sources.stamp(item["secret_enc"])


def _check_mcp_history(tool, history):
    # compose() forwards user uploads. Assistant documents are download links to generated results.
    if not mcp_sections.chat_attachments(tool) and any(
        a["message_role"] == "user" for group in history.values() for a in group
    ):
        raise mcp_client.refused("Этот инструмент MCP не принимает вложения диалога")
    if any(a["cleaner_used"] for group in history.values() for a in group):
        raise mcp_client.refused("Вложения, защищённые Cleaner, нельзя передавать через MCP", "cleaner_forced")


def _needs_web_consent(chat_id: str, consent: "float | None") -> bool:
    """В истории диалога есть вложение из расшифровки новее подтверждения «расшифровка и Exa»
    (`chats.web_consent`; NULL — не было): запросы модели к Exa составлены из всей истории. Согласие модели
    хранится отдельно (`_transcript_consent`). Новая расшифровка требует нового подтверждения для Exa."""
    return state.DB.execute(
        "SELECT 1 FROM messages m JOIN attachments a ON a.message_id = m.id WHERE m.chat_id = ?"
        " AND a.source_transcript_id IS NOT NULL AND (? IS NULL OR m.created > ?) LIMIT 1",
        (chat_id, consent, consent)).fetchone() is not None


def _web_consent(chat_id, row, confirmed, now, kinds, mcp_ids):
    if "search" not in kinds and not mcp_ids:
        return
    if confirmed:
        state.DB.execute("UPDATE chats SET web_consent = ? WHERE id = ?", (now, chat_id))
    elif _needs_web_consent(chat_id, row["web_consent"]):
        raise HTTPException(409, {"code": "external_web", "message": (
            "Запросы из расшифровки могут уйти на MCP-серверы — подтвердите" if mcp_ids
            else "Запросы, составленные из расшифровки, могут уйти во внешний поиск — подтвердите")})


def _chat_connection(user_id: int, conn_id: "int | None") -> "Connection | None":
    """Подключение диалога, видимое учётке; None — не выбрано, удалено или общее закрыто группами доступа
    (access.py). Закрытое выглядит как удалённое, но строка диалога его хранит: доступ вернули — диалог снова на нём."""
    if conn_id is None:
        return None
    try:
        return connections.get(user_id, conn_id)
    except HTTPException:
        return None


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
    out, conn = _chat_out(row), _chat_connection(user_id, row["connection_id"])
    out["closed_connection_id"] = row["connection_id"] if conn is None else None
    if conn is None:                                 # удалено или закрыто группами — страница просит выбрать модель
        out["connection_id"] = None
    model = row["model"] or ""
    out["local"] = conn is not None and sections.is_local(conn, model)
    out["dropped"] = conn is not None and connections.dropped(conn)
    out["cleaner"] = conn is not None and conn.cleaner
    out["routed"] = conn is not None and conn.routed          # ход идёт через шлюз Cleaner (cleaner_route)
    out["transcript_consent_free"] = conn is not None and _consent_free(conn, model)
    endpoint = connections.chat_recipient(conn, model) if conn is not None else None
    if row["mcp_model_sid"] is not None:
        out["mcp_attachments"] = mcp_sections.chat_attachments(model_tool)
        try:
            endpoint = _mcp_chat_endpoint(mcp_client.row(user_id, row["mcp_model_sid"]))
        except HTTPException:
            endpoint = None
    out["external"] = (endpoint is not None and not out["transcript_consent_free"]
                       and _transcript_consent(row["id"], endpoint, model)[0])
    out["web"] = bool(row["web"])
    out["proxied"] = conn is not None and conn.proxied
    controls = mcp_sections.chat_controls(model_tool)
    mcp_ok = controls["mcp_ok"]
    out["model_protected"] = item is not None and bool(item["protected"])
    out["web_tools"] = [] if out["cleaner"] or out["model_protected"] else web.tools_for(conn, mcp_model=mcp_ok)
    out["external_web"] = out["web"] and "search" in out["web_tools"] and _needs_web_consent(
        row["id"], row["web_consent"])
    out["thinking"] = bool(row["thinking"])
    out["thinking_ok"] = bool(_thinking_mode(conn, model) if conn is not None else controls["thinking_ok"])
    # уровень рассуждения диалога и выбирается ли он у подключения (profiles.effort_ok)
    out["effort"] = row["effort"]
    out["effort_levels"] = list(profiles.EFFORTS) if conn is not None and profiles.effort_ok(conn) else controls["effort_levels"]
    out["effort_ok"] = bool(out["effort_levels"])
    out["sampling"] = json.loads(row["sampling"] or "{}")
    # MCP: `mcp_ids` — действующий набор (явные и общие по умолчанию), `mcp_off` — выключенные общие,
    # `mcp_tools_off` / `mcp_tools_on` — выключенные и явно включённые инструменты {sid: [имена]}
    out["mcp_ids"] = mcp_sources.dialog_servers(user_id, row, conn)
    out["mcp_off"] = json.loads(row["mcp_off"])
    off, on = mcp_sources.tool_state(row["mcp_tools_off"])
    out["mcp_tools_off"] = {str(sid): sorted(names) for sid, names in off.items()}
    out["mcp_tools_on"] = {str(sid): sorted(names) for sid, names in on.items()}
    out["mcp_ok"] = mcp_ok or (out["proxied"] and not out["cleaner"])
    out["mcp_file_consent"] = mcp_files.consent_state(user_id, row)   # {sid: "allowed" | "refused"}
    if out["mcp_ids"] and out["mcp_ok"] and _needs_web_consent(row["id"], row["web_consent"]):
        out["external_web"] = True
    role = _role(user_id, row["role_id"])
    out["role"] = {"id": role["id"], "name": role["name"]} if role else None
    return out


def _thinking_mode(conn, model):
    return profiles.thinking_mode(conn, model_options.api_id(conn, "chat", model),
                                  local=sections.is_local(conn, model)) if conn is not None and model else ""


def reasoning_options(conn, model, row, tool=None):
    enabled = bool(row["thinking"])
    override = json.loads(row["sampling"] or "{}").get("reasoning_effort")
    level = override if override is not None else row["effort"]
    if conn is None:
        params = {"reasoning_effort": level}
        if mcp_sections.chat_controls(tool)["thinking_ok"]:
            return enabled, params | {"thinking": enabled}
        return None, params
    mode = _thinking_mode(conn, model)
    if mode:
        params = profiles.thinking_params(mode, enabled, level)
        if enabled and override and mode == "template":
            params["reasoning_effort"] = override
        return enabled, params
    params = profiles.effort_params(conn, level)
    if override and not params:
        params["reasoning_effort"] = override
    return None, params


def _chat_pair(user_id: int, conn_id: "int | None", model: "str | None") -> tuple[Connection, str]:
    """Подключение и модель диалога из раздела «Чат» (sections.resolve): чужое — 404 gone, не
    отмеченная модель — 422, нет умолчания — 409 no_model."""
    return sections.resolve(user_id, "chat", conn_id, (model or "").strip() or None)


def _admit(user_id: int, conn: Connection, model: str, mcp_ids: "str | None" = None) -> None:
    """Допуски подключения до вызова модели — общие для хода и «Сжать сейчас» (история уходит модели в обоих):
    адрес убран из списка — 409 `server`; облачная роль srvllm при принудительном Cleaner — 409 `cleaner_forced`
    (`cleaner_route.refuse_forced`); общее подключение — модель отмечена для учётки (`_chat_pair`, иначе 422)."""
    if connections.dropped(conn):                    # ни сервер, ни браузер туда не пойдут
        raise HTTPException(409, {"code": "server", "message": sections.unlisted(conn)})
    if mcp_ids is not None and (not conn.proxied or conn.cleaner) and mcp_client.present(user_id, mcp_ids):
        raise mcp_client.refused("MCP доступен для моделей через сервер, кроме Cleaner")
    cleaner_route.refuse_forced(conn, "chat", model)
    if conn.shared:
        _chat_pair(user_id, conn.id, model)


def _consent_free(conn: Connection, model: str) -> bool:
    """Расшифровку можно передать внутреннему API модели или через Cleaner без отдельного подтверждения."""
    return conn.cleaner or conn.routed or bool(sections.transcript_local_models(conn, (model,)))


def _mark_routed(conn: Connection, chat_id: str) -> None:
    """История диалога уходит через шлюз Cleaner (`conn.routed`: ход и «Сжать сейчас»): вложения его сообщений
    отмечаются `attachments.cleaner_used` — прежний код при откате не отдаст их внешнему источнику (шаг 79)."""
    if conn.routed:
        state.DB.execute("UPDATE attachments SET cleaner_used = 1 WHERE cleaner_used = 0 AND message_id IN"
                         " (SELECT id FROM messages WHERE chat_id = ?)", (chat_id,))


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
    live = STREAMS.get(row["id"])
    steps = live.steps if live else json.loads(row["tools"] or "[]")
    reasoning, seconds = live.thought_out() if live else (row["reasoning"], row["reasoning_sec"])
    content = live.content if live else row["content"]
    error = None
    if not live and row["status"] == "error" and row["role"] == "assistant":
        error = row["error"] or (row["content"] if row["content"].startswith(SCAN_FAILED) else None)
        if error is not None and content == error:
            content = ""
    out = {"id": row["id"], "role": row["role"], "content": content,
           "cleaner_raw": row["cleaner_raw"],
           # ход ушёл через шлюз Cleaner: у Cleaner можно спросить, что получила модель (`messages.cleaner_request`)
           "cleaner_sent": bool(row["cleaner_request"]),
           "error": error,
           "status": row["status"], "via": row["via"], "model": row["model"], "created": row["created"],
           "live": _alive(row),
           "attachments": [views[a["id"]] if views is not None else _attachment_out(a) for a in atts],
           "tools": [web.public(file_step(s) if file_step else s) for s in steps], "reasoning": reasoning, "reasoning_sec": seconds,
           "ocr": live.scan_state if live else None, "wait": live.waited() if live else None,
           "card": card.info("chat", row["id"]) if live and live.card_wait is not None else None,
           "todo": json.loads(row["todo"]) if row["todo"] else None,   # план ответа (chat_tools.TODO_WRITE)
           # токены `{in, out, cached, reasoning}` (чего шлюз не назвал — ключа нет) и время ответа; у идущего — null
           "usage": json.loads(row["usage"]) if row["usage"] else None,
           "gen_ms": row["gen_ms"], "total_ms": row["total_ms"]}
    if row["status"] == "streaming":                 # продолжение после паузы: в строке — числа части до паузы
        out["usage"] = out["gen_ms"] = out["total_ms"] = None
    if row["applied_parameters"]:
        out["applied_parameters"] = json.loads(row["applied_parameters"])
    out["skill"] = chat_skills.view(row)          # навык в начале сообщения {name, chars, parts} или None
    if pending and row["id"] in pending:
        out["pending"] = pending[row["id"]]
    if live and live.recovery:
        out["recovery"] = live.recovery
    if live and live.reported_tokens is not None:
        out["turn_tokens"] = live.reported_tokens
    return out


def _attachment_out(a, scans: dict | None = None, sources: set | None = None, rescan: set | None = None,
                    excerpts: set | None = None) -> dict:
    """Вложение сообщения; из расшифровки — ещё `source` (есть ли ещё своя расшифровка: ссылка «к записи»);
    документ, чей скан ещё распознаётся, — `ocr {id}` (знаков у него пока нет; страница опрашивает документ).
    Текст есть — скан кончился: запроса нет. `rescan: true` — скан вложения кончился с нераспознанными
    страницами («Распознать заново», `POST /api/attachments/{id}/ocr`); `excerpts: true` — последний ход отдал
    документ модели выдержками (`knowledge.big_attachments`, «модель видит выдержки»); оба считаются только в GET
    диалога."""
    import ocr
    out = {"id": a["id"], "kind": a["kind"], "name": a["name"], "media_id": a["media_id"], "chars": a["chars"]}
    if a["kind"] == "document" and a["text"] is None:
        pending = ocr.pending(a["user_id"], [a["id"]]) if scans is None else scans.get(a["id"], [])
        if pending:
            out["ocr"] = {"id": pending[0]}
    if rescan is not None and a["id"] in rescan:
        out["rescan"] = True
    if excerpts is not None and a["id"] in excerpts:
        out["excerpts"] = True
    if a["source_transcript_id"] is not None:
        exists = (state.DB.execute("SELECT 1 FROM transcripts WHERE id = ? AND user_id = ? AND deleted IS NULL",
                                   (a["source_transcript_id"], a["user_id"])).fetchone() is not None
                  if sources is None else a["source_transcript_id"] in sources)
        out["source"] = {"transcript_id": a["source_transcript_id"], "exists": exists}
    return out


def _sane(text: str) -> str:
    """Текст модели без одиночных суррогатов UTF-16 (`\\ud800` в JSON потока): SQLite такой не кодирует, и ответ
    навсегда остался бы `streaming`. Пара суррогатов — свой символ, одиночный — U+FFFD."""
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _sane_strings(obj: dict) -> dict:
    """`object_hook` разбора куска потока: строки объекта — `_sane`."""
    return {k: _sane(v) if isinstance(v, str) else v for k, v in obj.items()}


def _finish(message_id: str, chat_id: str, content: str, status: str, reasoning: "str | None" = None,
            reasoning_sec: "float | None" = None, error: "str | None" = None, *, usage: "dict | None" = None,
            gen_ms: "int | None" = None, total_ms: "int | None" = None, applied_parameters=None) -> bool:
    """Итог идущего ответа (`error` — причина отказа словами; `usage`, `gen_ms`, `total_ms` — токены и время ответа,
    `StreamTask.metrics`); False — он уже сохранён (или удалён)."""
    done = state.DB.execute("UPDATE messages SET content = ?, status = ?, reasoning = ?, reasoning_sec = ?, error = ?,"
                            " usage = ?, gen_ms = ?, total_ms = ?, applied_parameters = ? WHERE id = ? AND status = 'streaming'",
                            (content, status, reasoning, reasoning_sec, error,
                             json.dumps(usage) if usage else None, gen_ms, total_ms, json.dumps(applied_parameters) if applied_parameters else None,
                             message_id)).rowcount == 1
    if done:
        state.DB.execute("UPDATE chats SET updated = ? WHERE id = ?", (clock.NOW(), chat_id))
    return done


async def _finish_answer(uid, message_id, chat_id, content, status, *thought, guard=None, **fields):
    from chat_project_files import ready_attachment_count, store_attachments

    def finish():
        if guard is not None:
            guard()
        return _finish(message_id, chat_id, content, status, *thought, **fields)

    if status != "done":
        return finish()
    try:
        row = _chat_row(uid, chat_id)
    except HTTPException as exc:
        if exc.status_code in (403, 404):
            return finish()
        raise
    if row["protected_used"] or row["project_id"] is None:
        return finish()
    request_text = ""
    if "```" in content or "~~~" in content or content.lstrip().startswith("<"):
        source = state.DB.execute(
            "SELECT content FROM messages WHERE chat_id=? AND role='user' AND (created, rowid) < "
            "(SELECT created, rowid FROM messages WHERE chat_id=? AND id=?) ORDER BY created DESC, rowid DESC LIMIT 1",
            (chat_id, chat_id, message_id)).fetchone()
        request_text = source[0] if source else ""
    rendered = await asyncio.to_thread(chat_artifacts.collect, content, request_text)
    if not rendered:
        return finish()
    try:
        count = ready_attachment_count(uid, chat_id, message_id)
        remaining = max(0, chat_artifacts.MAX_FILES - count)
        if not remaining:
            return finish()
        async with asyncio.timeout(media.SAVE_TIMEOUT_SEC):
            await store_attachments(uid, chat_id, message_id, rendered[:remaining],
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
    count = state.DB.execute("UPDATE messages SET status = 'error', content = content || ?"
                             " WHERE status = 'streaming' AND via = 'server'", (INTERRUPTED,)).rowcount
    if count:
        log.warning("чат: %d ответов прервано перезапуском", count)


def _turn_receipt(chat_id: str, request_id: str | None, body: TurnIn | None = None) -> dict | None:
    if request_id is None:
        return None
    receipt = state.DB.execute("SELECT * FROM chat_turn_requests WHERE chat_id=? AND request_id=?",
                               (chat_id, request_id)).fetchone()
    if receipt is None:
        return None
    if body is not None and receipt["fingerprint"] != _turn_fingerprint(body):
        raise HTTPException(409, {"code": "request_conflict", "message": "Эта отправка уже содержит другое сообщение"})
    # ответ, ставший невыбранным вариантом («Ответить заново»), — тоже «заменён»
    if state.DB.execute("SELECT 1 FROM messages WHERE id=? AND chat_id=? AND unchosen = 0",
                        (receipt["assistant_message_id"], chat_id)).fetchone() is None:
        raise HTTPException(409, {"code": "request_gone", "message": "Ответ этой отправки уже заменён или удалён"})
    return {"user_message_id": receipt["user_message_id"], "assistant_message_id": receipt["assistant_message_id"]}


def _turn_fingerprint(body: TurnIn) -> str:
    # Consent/one-use Cleaner tickets may change before acceptance. No copy of the text is stored.
    fields = [body.text, body.attachment_ids, body.regenerate]
    if body.edit is not None:
        fields += [body.edit.id, body.edit.last_id]
        if body.edit.remove_attachment_ids:
            fields.append(body.edit.remove_attachment_ids)
    if body.skill_id is not None or body.skill_keep:    # только тогда: отпечатки прежних отправок не меняются
        fields.append([body.skill_id, body.skill_keep])
    raw = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()
