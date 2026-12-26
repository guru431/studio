"""Чат (спека 2026-10-19-studio-pwa, раздел 7.7): диалоги, вложения (документы и фото), сборка
контекста и ход диалога.

1. Ход: сообщение пользователя и его вложения, сборка контекста (`compose`, картинок — не больше
   предела подключения `profiles.max_images` на весь запрос) и проверка предела модели — одной транзакцией без await внутри; не
   помещается — 413 и в базе ничего нет.
2. Подключение из списка администратора (`proxied`) — модель зовёт сервер. Запрос ведёт фоновая
   `StreamTask`: читает модель до конца и сохраняет ответ, даже если клиент ушёл; поток SSE
   ответа только читает её очередь (клиент ушёл — очередь не пополняется). Пока данных нет, раз в
   PING_SEC в поток идёт `: ping` — холодная модель грузится минутами, а Apache рвёт молчащую
   линию. Ответ — до ANSWER_MAX знаков и STREAM_TOTAL_SEC, конец — `[DONE]` или `finish_reason`
   (без них — ошибка), у пользователя сразу — не больше USER_STREAMS таких ответов (429). Шлюз студии
   ответил 503 (карта занята) — ход ждёт и повторяет (RETRY_SEC, WAIT_MAX_SEC; событие `wait`, «Не ждать» —
   `POST .../nowait`). Причина отказа ответа — `messages.error`. Поток SSE сверяет сессию и блокировку
   «Чата»: закрылась — событие `closed`, а ответ дочитывается.
   С «Интернетом» (`chats.web`, спека 2026-10-21-studio-chat-internet) запрос несёт tools, и ответ идёт
   кругами: вызовы модели исполняет web.call, шаги — в `messages.tools` по одному (событие SSE `tool`).
3. Прямое подключение — браузер зовёт модель сам: ход отдаёт ему адрес и сообщения, готовый
   ответ браузер кладёт `PUT .../messages/{id}`. Пока читает, раз в ~15 с шлёт признак жизни
   (`POST .../messages/{id}/alive`, время — в `alive_at`): ответ без признака дольше ALIVE_SEC —
   брошенный (вкладку закрыли) — «прервано»; живой другие вкладки показывают идущим, и новый ход
   ждёт его, как ответ сервера.
4. Вложение, которое так и не отправили, удаляется крестиком (`DELETE /api/attachments/{id}`) или
   уборкой (`sweep_attachments`) через ORPHAN_SEC.
5. Вложение из расшифровки (`source_transcript_id`) в истории диалога — ход и повтор только с `external_ok`,
   если получателю ещё не дали согласие после последнего такого вложения (`_transcript_consent`), иначе 409 `external`.
   Внутренние API моделей и пути через Cleaner освобождены от подтверждения (`_consent_free`).
   Ход, которому «Интернет» даёт Exa, с такой расшифровкой новее `chats.web_consent` — только с `web_ok`,
   иначе 409 `external_web` (после `external`); `web_ok` ставит `web_consent` (`_needs_web_consent`).
6. База — только с цикла событий: в asyncio.to_thread уходят Pillow, разбор документов и файлы.
7. Журнал — только id и статусы: текст сообщений и документов, имена файлов и токены туда не идут.
8. Скан (спека 2026-10-27-studio-ocr-design, 6.5): PDF со страницами без текстового слоя при подключении
   раздела «Распознавание» через сервер — документ ocr.py, вложение без текста, пока он идёт. Ход через
   сервер с таким вложением (или с идущим сканом в истории диалога) создаётся как обычно, а StreamTask до
   запроса к модели ждёт документы (событие SSE `ocr`), затем собирает контекст и проверяет предел; срок
   ответа отсчитывается от готовности. Прямому подключению — 409 `not_ready`: ждёт страница.
"""
import asyncio
import auth
import chat_context
import chat_dialogs
import chat_pending
import chat_records
import chat_skills
import chat_system
import chat_uploads
import cleaner_client as cleaner
import cleaner_route
import clock
import connections
import json
import knowledge
import mcp_client
import mcp_sources
import model_options
import operations
import profiles
import protected_policy
import state
import uuid
import web
from chat_context import (
    ToolCall, _answered, _cancel, _ended_with, _excerpt_plan, _knowledge_step, _known_links,
    _pending_scans, _plan_excerpts, _sent_documents, _stop_unstarted, _text_calls, _too_big,
    _turn_context, _turn_specs, _usage_of, _usage_refused, _with_block, model_window, note_usage,
    request_chars, set_tool_rounds, spec_tokens, stop_all, stop_user, tool_rounds,
)
from chat_core import (
    AnswerIn, CleanerCopyIn, EditTurnIn, EstimateIn, TurnIn, _alive, _attachments, _busy, _cap_images,
    _chat_row, _chat_streams, _content, _document, _for_model, _for_summary, _gone, _last_skill,
    _last_user, _max_images, _merge, _messages, _prefix, _read_photos, _refused_turns, _role,
    _sees_images, _summary_head, _tool_excerpt, _touch_summary, compose, estimate_tokens, fill_photos,
    history_excerpt, photo_refs, ratio, today_line, unprotected,
)
from chat_dialogs import patch_chat, purge
from chat_limits import (
    ALIVE_SEC, ANSWERED, ANSWERED_SEC, ANSWER_MAX, ATTACHMENTS, ATTACH_MAX, BUSY, CALLS_PER_ROUND,
    CARD_BUSY, CHECK_SEC, CLEANER_DROPPED, CLEANER_IMAGES, COMPACTING, COMPACTING_BUSY, CONTEXT_KEEP,
    CONTEXT_REFUSED, CONTEXT_RETRY_SEC, CONTEXT_TTL_SEC, CONTEXT_WORDS, CONTINUE_NOTE, CUT_CONTEXT,
    CUT_LENGTH, CUT_LENGTH_REASON, CUT_OFF, CUT_SIZE, CUT_TIME, CUT_TIME_PARTS, DEFAULT_RATIO,
    DOC_MIME, DROPPED, DUPLICATE, ERROR_MAX, EXCERPT_GUESS, GAVE_UP, HISTORY_CUT, HISTORY_RESULT_CHARS,
    INTERRUPTED, LENGTH_RETRIES, LIMITS, LOOPED, MODELS_TIMEOUT_SEC, MODEL_ABORTED, NOT_READY,
    NO_ANSWER, NO_EFFORT, NO_MCP, NO_OCR, NO_ROOM, NO_TOOLS, NO_TOOLS_SEC, NO_USAGE, NO_WEB_TOOLS,
    ORPHAN_SEC, PARAM_TOO_BIG, PARTS_TOTAL_SEC, PAUSED, PING_SEC, PROTECTED_OUT, PROTECTED_PREVIEW,
    RATIO_RANGE, REASONING_CUT, REASONING_MAX, REFUSED, RESERVE_TOKENS, RESULT_IMAGES_MAX,
    RESULT_IMAGES_NOTE, RETRY_SEC, ROUNDS_MAX, ROUNDS_MIN, SAVE_SEC, SCAN_FAILED, SCAN_POLL_SEC,
    STORAGE, STRAY_MAX, STREAMS, STREAM_READ_SEC, STREAM_TOTAL_SEC, SUGGESTIONS_MAX, SUMMARY_BLOCK,
    SUMMARY_BUSY, SUMMARY_END, SUMMARY_FAILED, SUMMARY_NOTE, SUMMARY_REPAIR, SUMMARY_ROUNDS,
    SUMMARY_THRESHOLD, SUMMARY_TOKENS, TEXT_MAX, THINK_EVERY_SEC, THINK_LONG, TIME_WORDS, TITLE_CHARS,
    TOOLS_REFUSED, TOOL_CONTEXT_CUT, TOOL_ROUNDS, TOO_LONG, TOO_LONG_WORDS, TOO_MANY, USER_STREAMS,
    USAGE_MAX, MS_MAX, WAIT_MAX_SEC, WEB_NOTE, WEB_OFF, WEB_UNAVAILABLE_NOTE, log,
)
from chat_mcp_turn import create_mcp_turn
from chat_records import (
    _admit, _attachment_out, _chat_connection, _chat_pair, _check_mcp_history, _consent_free,
    _external, _finish, _finish_answer, _mark_routed, _mcp_chat_endpoint, _message_out, _sane,
    _sane_strings, _transcript_consent, _turn_fingerprint, _turn_receipt, _web_consent, reasoning_options, recover,
)
from chat_stream import StreamTask, _EventStream, _ended, _events
from chat_summary import _estimated, compact_chat, summarize_dialog
from chat_summary_plan import _can_summarize, _history_end, _summary_plan
from chat_uploads import _free_attachments, start_sweeper, sweep_attachments
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

router = APIRouter(prefix="/api")


def _new_variant(chat_id: str) -> str:
    """Перед «Ответить заново»: ответы на последнее сообщение пользователя остаются невыбранными вариантами
    (`messages.unchosen`), новый ответ станет выбранным; пустые (ошибка без слов, остановлен до первого слова)
    удаляются — сравнивать нечего. Итог — id последнего сообщения пользователя."""
    user = _last_user(chat_id)
    if user is None:
        raise HTTPException(409, {"code": "nothing", "message": "нечего переспрашивать"})
    after = (chat_id, user["created"], user["rowid"])
    _touch_summary(*after)
    state.DB.execute("DELETE FROM messages WHERE chat_id = ? AND role = 'assistant' AND content = ''"
                     " AND (created, rowid) > (?, ?)", after)
    state.DB.execute("UPDATE messages SET unchosen = 1 WHERE chat_id = ? AND role = 'assistant'"
                     " AND (created, rowid) > (?, ?)", after)
    return user["id"]


def _user_turn(chat_id: str, message_id: str):
    row = state.DB.execute("SELECT rowid, * FROM messages WHERE chat_id = ? AND id = ? AND role = 'user'",
                           (chat_id, message_id)).fetchone()
    if row is None:
        raise _gone("такого сообщения нет")
    return row


def _edit_target(chat_id: str, body: TurnIn):
    if body.edit is None:
        return None
    if body.regenerate:
        raise HTTPException(422, {"code": "invalid", "message": "нельзя одновременно изменить ход и повторить ответ"})
    target = _user_turn(chat_id, body.edit.id)
    # последнее, что видит страница, — выбранный вариант ответа (_with_variants)
    last = state.DB.execute("SELECT id FROM messages WHERE chat_id = ? AND unchosen = 0"
                            " ORDER BY created DESC, rowid DESC LIMIT 1", (chat_id,)).fetchone()
    if last["id"] != body.edit.last_id:
        raise HTTPException(409, {"code": "edit_stale", "message": "диалог изменился — откройте сообщение заново"})
    return target


def _edit_files(edit: EditTurnIn, history: dict) -> list:
    original = history.get(edit.id, [])
    removed = set(edit.remove_attachment_ids)
    if not removed.issubset(a["id"] for a in original):
        raise HTTPException(409, {"code": "edit_stale", "message": "диалог изменился — откройте сообщение заново"})
    return [a for a in original if a["id"] not in removed]


def _trim_edit(chat_id: str, target, edit: EditTurnIn) -> None:
    """Только внутри транзакции хода. Отказ оставляет исходные вложения и ответы на месте."""
    _touch_summary(chat_id, target["created"], target["rowid"])
    state.DB.execute("DELETE FROM messages WHERE chat_id = ? AND (created, rowid) > (?, ?)",
                     (chat_id, target["created"], target["rowid"]))
    state.DB.executemany("DELETE FROM attachments WHERE message_id = ? AND id = ?",
                         [(edit.id, aid) for aid in edit.remove_attachment_ids])


@router.delete("/chats/{chat_id}/turns/{user_message_id}", status_code=204)
async def delete_turn(chat_id: str, user_message_id: str, request: Request):
    uid = request.state.user.id
    _chat_row(uid, chat_id)
    _busy(chat_id)
    target = _user_turn(chat_id, user_message_id)
    start = (target["created"], target["rowid"])
    next_turn = state.DB.execute(
        "SELECT created, rowid FROM messages WHERE chat_id = ? AND role = 'user' AND (created, rowid) > (?, ?)"
        " ORDER BY created, rowid LIMIT 1", (chat_id, *start)).fetchone()
    state.DB.execute("BEGIN")
    try:
        _touch_summary(chat_id, *start)
        if next_turn is None:
            state.DB.execute("DELETE FROM messages WHERE chat_id = ? AND (created, rowid) >= (?, ?)",
                             (chat_id, *start))
        else:
            state.DB.execute("DELETE FROM messages WHERE chat_id = ? AND (created, rowid) >= (?, ?)"
                             " AND (created, rowid) < (?, ?)", (chat_id, *start, *next_turn))
        state.DB.execute("UPDATE chats SET updated = ? WHERE id = ?", (clock.NOW(), chat_id))
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    return Response(status_code=204)


def _title(text: str) -> str | None:
    lines = text.strip().splitlines()
    if not lines:
        return None
    return lines[0].strip()[:TITLE_CHARS].rstrip() or None


def _cleaner_messages(uid, chat_id, body, atts, model, conn):
    edit = _edit_target(chat_id, body)
    if _pending_scans(uid, chat_id, atts, edit, body.edit):
        raise HTTPException(409, {"code": "not_ready", "message": NOT_READY})
    if any(a["kind"] == "document" and a["text"] is None for a in atts):
        raise cleaner.refused("Документ ещё не распознан")
    last = state.DB.execute("SELECT id FROM messages WHERE chat_id = ? AND unchosen = 0" +
                            (" AND role = 'user'" if body.regenerate else "") +
                            " ORDER BY created DESC, rowid DESC LIMIT 1", (chat_id,)).fetchone()
    if body.regenerate and last is None:
        raise cleaner.refused("Нечего переспрашивать")
    limit = profiles.max_images(conn)
    messages = compose(chat_id, last["id"], model, limit) if last and edit is None else []
    text, _ = chat_skills.apply(uid, body, edit)     # с текстом навыка — как его запишет ход
    if edit is not None:
        kept = _edit_files(body.edit, _attachments(chat_id))
        messages = compose(chat_id, edit["id"], model, limit, replacement=(text, [*kept, *atts]))
    elif not body.regenerate:
        content = _content(text, atts)
        if messages and messages[-1]["role"] == "user":
            messages[-1]["content"] = _merge(messages[-1]["content"], content)
        else:
            messages.append({"role": "user", "content": content})
        _cap_images(messages, limit)                 # фото этого хода — в тот же предел запроса
    # Cleaner — дата и роль диалога, профиля у него нет
    row = _chat_row(uid, chat_id)
    return chat_system.wrap(chat_system.base(uid, None, _role(uid, row["role_id"]), row["project_id"]), messages)


@router.post("/chats/{chat_id}/cleaner-preview")
async def cleaner_preview(chat_id: str, body: TurnIn, request: Request):
    uid = request.state.user.id
    row = unprotected(_chat_row(uid, chat_id))
    _busy(chat_id)
    conn = _chat_connection(uid, row["connection_id"])
    if conn is None:
        raise cleaner.refused("Выберите подключение Cleaner")
    if mcp_client.present(uid, row["mcp_ids"]) and (not conn.proxied or conn.cleaner):
        raise mcp_client.refused("MCP доступен для моделей через сервер, кроме Cleaner")
    atts = [] if body.regenerate else _free_attachments(uid, body.attachment_ids, through_cleaner=True)
    edit = _edit_target(chat_id, body)
    saved = _edit_files(body.edit, _attachments(chat_id)) if edit is not None else []
    _validate_turn(body, atts, saved)
    if not row["model"]:
        raise cleaner.refused("Выберите модель диалога")
    messages = _cleaner_messages(uid, chat_id, body, atts, row["model"], conn)
    preview, shown = await cleaner.prepare(conn, "chat", chat_id, row["model"], messages,
                                          [rule.model_dump() for rule in body.cleaner_rules], local=body.cleaner_local)
    operations.check(uid)
    unprotected(_chat_row(uid, chat_id))
    return {"ticket": cleaner.remember(preview), **shown}


@router.post("/chats/{chat_id}/cleaner-copy")
async def cleaner_copy(chat_id: str, body: CleanerCopyIn, request: Request):
    uid = request.state.user.id
    row = unprotected(_chat_row(uid, chat_id))
    conn = _chat_connection(uid, row["connection_id"])
    if conn is None or not conn.cleaner:
        raise cleaner.refused("Выберите подключение Cleaner")
    message = state.DB.execute("SELECT * FROM messages WHERE id = ? AND chat_id = ?",
                               (body.message_id, chat_id)).fetchone()
    if message is None:
        raise _gone()
    atts = _attachments(chat_id).get(body.message_id, [])
    if any(a["kind"] == "document" and a["text"] is None for a in atts):
        raise cleaner.refused("Документ ещё не распознан")
    text = _content(message["content"], [a for a in atts if a["kind"] == "document"])
    result = await cleaner.redact(conn, "chat", chat_id, text)
    operations.check(uid)
    unprotected(_chat_row(uid, chat_id))
    return {"text": result}


@router.post("/chats/{chat_id}/estimate")
async def estimate(chat_id: str, body: EstimateIn, request: Request):
    """Заполнение контекста будущим ходом: системное сообщение (куски 1–3, как у хода), история (`compose`), текст
    и неотправленные вложения поля ввода — `estimate_tokens`, плюс описания инструментов хода через сервер
    (`_turn_specs`, `spec_tokens`) — по отношению пары (`ratio`); `limit` — окно модели (`model_window`) или None.
    Знания оцениваются без поиска и индексации, как до отправки хода."""
    uid = request.state.user.id
    return await _estimated(uid, _chat_row(uid, chat_id), body)

router.post("/chats/{chat_id}/compact")(compact_chat)


@router.get("/chats/{chat_id}/summary")
async def get_chat_summary(chat_id: str, request: Request):
    """Текст хранимого пересказа (кнопка «Показать» отметки в ленте); пересказа нет — 404 `gone`."""
    row = _chat_row(request.state.user.id, chat_id)
    if row["summary"] is None:
        raise _gone("пересказа нет")
    return {"text": row["summary"]}


@router.get("/chats/{chat_id}/turns/{request_id}")
async def turn_receipt(chat_id: str, request_id: str, request: Request):
    _chat_row(request.state.user.id, chat_id)
    receipt = _turn_receipt(chat_id, request_id)
    return {"accepted": receipt is not None, **(receipt or {})}


def _validate_turn(body, atts, saved):
    if (not body.regenerate and not body.text.strip() and not atts and not saved
            and body.skill_id is None and not body.skill_keep):
        raise HTTPException(422, {"code": "empty", "message": "пустое сообщение"})
    if len(atts) + len(saved) > ATTACH_MAX:
        raise HTTPException(422, {"code": "attachments", "message": ATTACHMENTS})


def _record_turn(row, body, mark, user_mid, answer_id, now, protected):
    title = row["title"] or (None if body.regenerate else _title(body.text) or chat_skills.title(mark))
    state.DB.execute("UPDATE chats SET title = ?, updated = ?, protected_used = max(protected_used, ?),"
                     " web = CASE WHEN protected_used OR ? THEN 0 ELSE web END WHERE id = ?",
                     (title, now, protected, protected, row["id"]))
    if body.request_id is not None:
        state.DB.execute("INSERT INTO chat_turn_requests(chat_id,request_id,fingerprint,user_message_id,assistant_message_id) VALUES (?, ?, ?, ?, ?)",
                         (row["id"], body.request_id, _turn_fingerprint(body), user_mid, answer_id))


def _start_stream(task, user_mid, request):
    STREAMS[task.message_id] = task
    task.task = asyncio.create_task(task.run())
    return _EventStream(task, user_mid, getattr(request.state, "digest", None))


@router.post("/chats/{chat_id}/turns")
async def create_turn(chat_id: str, body: TurnIn, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    row = _chat_row(uid, chat_id)
    receipt = _turn_receipt(chat_id, body.request_id, body)
    if receipt is not None:
        return {"replayed": True, **receipt}
    _busy(chat_id)
    if row["mcp_model_sid"] is not None:
        return await create_mcp_turn(uid, row, body, request)
    conn = _chat_connection(uid, row["connection_id"])
    if conn is None:                                 # не выбрано, удалено или закрыто группами доступа
        raise HTTPException(409, {"code": "no_connection", "message": "выберите подключение диалога"})
    if row["protected_used"] and not protected_policy.api_model_trusted(conn):
        raise mcp_client.refused(PROTECTED_OUT, "protected")
    model = row["model"]
    if not model:
        raise HTTPException(409, {"code": "no_model", "message": "выберите модель диалога"})
    _admit(uid, conn, model, row["mcp_ids"])          # те же допуски у «Сжать сейчас» — до записи хода
    edit = _edit_target(chat_id, body)
    atts = [] if body.regenerate else _free_attachments(uid, body.attachment_ids, protected=row["protected_used"],
                                                        through_cleaner=conn.cleaner or conn.routed)
    saved = _edit_files(body.edit, _attachments(chat_id)) if edit is not None else []
    _validate_turn(body, atts, saved)
    if conn.routed and any(a["kind"] == "image" for a in [*atts, *saved]):
        raise HTTPException(409, {"code": "cleaner_images", "message": CLEANER_IMAGES})
    # контекст Cleaner диалога — до записи хода: Cleaner недоступен или не настроен — отказ, история не меняется
    remote = await cleaner_route.context(conn, "chat", chat_id) if conn.routed else None
    limit = await chat_context.model_window(conn, model, sending=True)
    # описания инструментов хода — в проверку окна (п. 31(в)); каталоги MCP — из кэша (холодный — не дольше
    # mcp_sources.DEFAULT_WAIT_SEC); окно не известно — проверки нет, и ждать каталоги незачем
    rate = ratio(conn, model)
    last_user = _last_user(chat_id) if body.regenerate else None
    spec = (spec_tokens(await chat_context._turn_specs(uid, row, conn, model, last_user["content"] if last_user else body.text, atts), rate)
            if limit is not None and conn.proxied and not conn.cleaner else 0)
    operations.check(uid)
    auth.recheck(request)
    receipt = _turn_receipt(chat_id, body.request_id, body)
    if receipt is not None:
        return {"replayed": True, **receipt}
    _busy(chat_id)                                   # пока ждали список моделей, мог начаться другой ход
    if conn.shared:
        fresh = _chat_row(uid, chat_id)
        if fresh["connection_id"] != conn.id or fresh["model"] != row["model"]:
            raise HTTPException(409, {"code": "changed", "message": "Модель диалога изменилась — отправьте запрос заново"})
        _chat_pair(uid, conn.id, model)
    preview = None
    if conn.cleaner:
        fresh = _chat_row(uid, chat_id)
        if fresh["connection_id"] != conn.id or fresh["model"] != model:
            raise cleaner.refused("Модель диалога изменилась: проверьте запрос ещё раз")
        messages = _cleaner_messages(uid, chat_id, body, atts, model, conn)
        preview = cleaner.take(body.cleaner_ticket, conn, chat_id, model, messages)
        if preview.route == "local":
            model = preview.local_model
            limit = model_options.get(conn, "chat", model).get("context_window")
    via = "server" if conn.proxied else "browser"
    # скан ещё распознаётся: ход через сервер подождёт его в StreamTask, прямой — ждёт страница
    scans = _pending_scans(uid, chat_id, atts, edit, body.edit)
    if scans and via == "browser":
        raise HTTPException(409, {"code": "not_ready", "message": NOT_READY})
    free = _consent_free(conn, model)
    now, answer_id = clock.NOW(), uuid.uuid4().hex
    # без await до COMMIT: другой запрос не вклинится, отказ откатывает всё
    state.DB.execute("BEGIN")
    try:
        # инструменты «Интернета» этого хода — по кнопке, какой она стала к ходу (`row` прочитан до await
        # model_window); прямому подключению — никаких. Ключ Exa не расшифровался — шаги поиска скажут это (web.NO_KEY)
        fresh = _chat_row(uid, chat_id)
        if (any(fresh[k] != row[k] for k in ("connection_id", "model", "mcp_model_sid"))
                or _chat_connection(uid, fresh["connection_id"]) != conn):
            raise HTTPException(409, {"code": "changed", "message": "Подключение изменилось — повторите запрос"})
        _admit(uid, conn, fresh["model"], fresh["mcp_ids"])
        if fresh["protected_used"] and not protected_policy.api_model_trusted(conn):
            raise mcp_client.refused(PROTECTED_OUT, "protected")
        if atts:
            atts = _free_attachments(uid, body.attachment_ids, protected=fresh["protected_used"],
                                     through_cleaner=conn.cleaner or conn.routed)
        edit = _edit_target(chat_id, body)
        if edit is not None and (fresh["connection_id"] != row["connection_id"] or fresh["model"] != row["model"]):
            raise HTTPException(409, {"code": "edit_stale", "message": "диалог изменился — откройте сообщение заново"})
        content, mark = chat_skills.apply(uid, body, edit)    # навык — в начале сообщения; отказ — до записи
        chat_pending.supersede(chat_id)              # открытая пауза ответа больше не ждёт
        # куски 1–3 системного сообщения и параметры профиля — снимок на начало хода; профиль общего подключения
        # браузеру не уходит (его текст и параметры учётке не видны)
        profiled = conn if conn.proxied or not conn.shared else None
        system = chat_system.base(uid, profiled, _role(uid, fresh["role_id"]), fresh["project_id"])
        params = profiles.request_params(profiled, model) if profiled is not None else {}
        sampling = {} if conn.cleaner else json.loads(fresh["sampling"] or "{}")
        params.update({k: v for k, v in sampling.items() if k != "reasoning_effort"})
        thinking, reasoning = reasoning_options(conn, model, fresh)
        params |= reasoning
        kinds = (web.tools_for(conn)
                 if fresh["web"] and not fresh["protected_used"] and not conn.cleaner else [])
        mcp_ids = mcp_sources.dialog_servers(uid, fresh, conn)
        mcp_explicit = mcp_client.present(uid, fresh["mcp_ids"])
        # ответ прямого подключения, который так и не сохранили (вкладку закрыли), — не вечная загрузка;
        # живой ответ сюда не доходит: его ждёт _busy
        state.DB.execute("UPDATE messages SET status = 'error' WHERE chat_id = ? AND via = 'browser'"
                         " AND status = 'streaming'", (chat_id,))
        # Новый ход оставляет выбранный вариант. Правка удаляет хвост и переиспользует сообщение.
        if not body.regenerate:
            if edit is None:
                state.DB.execute("DELETE FROM messages WHERE chat_id = ? AND unchosen = 1", (chat_id,))
                user_mid = uuid.uuid4().hex
                state.DB.execute("INSERT INTO messages(id, chat_id, role, content, skill, status, via, model, created)"
                                 " VALUES (?, ?, 'user', ?, ?, 'done', ?, ?, ?)",
                                 (user_mid, chat_id, content, mark, via, model, now))
            else:
                user_mid = edit["id"]
                _trim_edit(chat_id, edit, body.edit)
                state.DB.execute("UPDATE messages SET content = ?, skill = ?, via = ?, model = ? WHERE id = ?",
                                 (content, mark, via, model, user_mid))
            for a in atts:
                if state.DB.execute("UPDATE attachments SET message_id = ? WHERE id = ? AND message_id IS NULL",
                                    (user_mid, a["id"])).rowcount != 1:
                    raise _gone("вложения нет или оно уже отправлено")
        # При повторе прежний ответ ещё на месте. Новый наследует согласие для того же получателя.
        ask, consent = ((False, None) if free else _transcript_consent(
            chat_id, connections.chat_recipient(conn, model), model, confirmed=body.external_ok))
        if ask:
            raise _external(conn)
        if body.regenerate:
            user_mid = _new_variant(chat_id)
        # Exa получает запросы, составленные моделью из всей истории (6.10): расшифровка новее подтверждения —
        # только с `web_ok`; подтверждение — `now`, им покрыта и расшифровка этого хода (created = now)
        _web_consent(chat_id, fresh, body.web_ok, now, kinds, mcp_ids)
        # знания (выдержки больших документов, блок баз) ищутся после записи хода — в StreamTask, когда поток уже
        # идёт с пингами (прямому подключению — до ответа JSON); здесь — решение и проверка с оценкой выдержек.
        # Cleaner сверяет запрос с предпросмотром — без знаний
        kbs = not conn.cleaner and bool(knowledge.chat_kbs(uid, chat_id))
        cut, search = set(), False
        if scans:                                    # контекст и предел — после распознавания (_await_scans)
            messages, known = [], {}
        else:
            if conn.cleaner:
                messages = compose(chat_id, user_mid, model, profiles.max_images(conn))
                knowledge.release(knowledge.big_attachments(chat_id))
            else:
                cut, messages = _excerpt_plan(uid, chat_id, user_mid, model, _max_images(conn, model), system,
                                              limit, kbs, vectors=knowledge.vectors_for(
                                                  conn, protected=bool(fresh["protected_used"])), ratio=rate, extra=spec)
            search = bool(cut) or kbs
            known = _known_links(chat_id) if kinds else {}
            tokens = estimate_tokens(chat_system.wrap(system, messages), rate) + spec
            if (limit is not None and tokens > limit - RESERVE_TOKENS
                    and not _can_summarize(conn, chat_system.wrap(system, messages), limit, rate, spec)):
                log.info("чат %s: ход не помещается в контекст (~%d токенов)", chat_id[:8], tokens)
                raise _too_big(tokens, limit)
        # идущие ответы через сервер — по строкам `streaming` (и те, чей поток ещё не запущен)
        if via == "server" and state.DB.execute(
                "SELECT COUNT(*) FROM messages m JOIN chats c ON c.id = m.chat_id WHERE c.user_id = ?"
                " AND m.via = 'server' AND m.status = 'streaming'", (uid,)).fetchone()[0] >= USER_STREAMS:
            log.info("чат %s: ход отклонён — у пользователя идёт предел ответов", chat_id[:8])
            raise HTTPException(429, {"code": "streams", "message": (
                f"Сразу идёт не больше {USER_STREAMS} ответов в разных диалогах — дождитесь одного из них"
                " или остановите")})
        state.DB.execute("INSERT INTO messages(id, chat_id, role, content, status, via, model, created, alive_at,"
                         " transcript_consent) VALUES (?, ?, 'assistant', '', 'streaming', ?, ?, ?, ?, ?)",
                         (answer_id, chat_id, via, model, now, now, consent))
        _record_turn(fresh, body, mark, user_mid, answer_id, now, fresh["protected_used"])
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    refs = {}                                        # data: URL → id media (StreamTask.photos)
    try:
        if search and not conn.proxied:              # прямое подключение: знания — до ответа JSON, после записи хода
            found = []
            messages = await _turn_context(uid, chat_id, user_mid, model, conn, system, limit, cut, {},
                                           ratio=rate, extra=spec, found=found)
            auto = _knowledge_step(found)
            if auto is not None:                     # источники под ответом — шагом идущего ответа
                state.DB.execute("UPDATE messages SET tools = ? WHERE id = ? AND status = 'streaming'",
                                 (json.dumps([auto], ensure_ascii=False), answer_id))
        elif not scans and not search:
            photos = await fill_photos(chat_id, uid, messages, refs)   # файлы — после COMMIT и в потоке
            operations.check(uid)
            messages = chat_system.wrap(system, photos)
    except BaseException as e:
        # строка ответа уже в базе: без итога диалог считался бы занятым (см. _busy)
        words = STORAGE if isinstance(e, OSError) else None
        if isinstance(e, HTTPException) and e.status_code == 413:
            words = e.detail["message"]
        chat_records._finish(answer_id, chat_id, words or "", "error", error=words)
        if isinstance(e, OSError):                   # картинка вложения не прочиталась с шары
            log.warning("чат %s: вложение не прочиталось (%s)", chat_id[:8], type(e).__name__)
            raise HTTPException(503, {"code": "storage", "message": STORAGE}) from None
        raise
    # пока читались фото, ответ могли остановить, а диалог — удалить или убрать в корзину (и стиранием истории)
    answer = state.DB.execute("SELECT m.status FROM messages m JOIN chats c ON c.id = m.chat_id"
                              " WHERE m.id = ? AND c.deleted IS NULL", (answer_id,)).fetchone()
    if answer is None:
        raise _gone()
    if answer["status"] != "streaming":
        log.info("чат %s: ход %s остановлен до запроса к модели", chat_id[:8], answer_id[:8])
        return StreamingResponse(_ended(user_mid, answer_id, answer["status"]), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
    log.info("чат %s: ход %s, %s%s", chat_id[:8], answer_id[:8], via, " через Cleaner" if conn.routed else "")
    if not conn.proxied:
        return {"user_message_id": user_mid, "assistant_message_id": answer_id,
                "url": connections.chat_url(conn), "model": model_options.api_id(conn, "chat", model),
                "messages": messages, "params": params,
                "sampling": list(sampling)} | ({"thinking": thinking} if thinking is not None else {})
    st = StreamTask(user_id=uid, chat_id=chat_id, message_id=answer_id, conn=conn, model=model, messages=messages,
                    tools=kinds, limit=limit, known=known, mcp_ids=mcp_ids, params=params, sampling=sampling,
                    mcp_explicit=mcp_explicit, ratio=rate, spec_size=spec,
                    system=system,
                    thinking=thinking,
                    scans=scans, user_message_id=user_mid, cleaner_preview=preview, photos=refs, cut=cut,
                    search=search, cleaner_chat=remote)
    return _start_stream(st, user_mid, request)


@router.put("/chats/{chat_id}/messages/{message_id}")
async def put_answer(chat_id: str, message_id: str, body: AnswerIn, request: Request):
    """Ответ прямого подключения: браузер прочитал модель сам и кладёт итог (один раз). Тот же итог повторно —
    200, как в первый раз: ответ на первый PUT мог не дойти, и страница повторяет его после обрыва связи.
    `error` — слова ошибки страницы («Сервис ответил ошибкой (401)…»): хранятся у ответа со статусом `error`;
    `usage`, `gen_ms`, `total_ms` — токены и время, что страница прочитала сама (повтор итога их не переписывает)."""
    _chat_row(request.state.user.id, chat_id)
    row = state.DB.execute("SELECT role, status, via, content FROM messages WHERE id = ? AND chat_id = ?",
                           (message_id, chat_id)).fetchone()
    if row is None:
        raise _gone("такого сообщения нет")
    expected = ("assistant", body.status, "browser", body.content)
    if tuple(row) == expected:
        return {"id": message_id, "status": body.status}
    error = (body.error or "").strip() or None if body.status == "error" else None
    if (row["role"], row["status"], row["via"]) != ("assistant", "streaming", "browser"):
        raise HTTPException(409, {"code": "state", "message": "этот ответ уже сохранён"})
    finished = await _finish_answer(request.state.user.id, message_id, chat_id, body.content, body.status, error=error,
                                    guard=lambda: auth.recheck(request),
                                    usage=body.usage.model_dump(by_alias=True, exclude_none=True) if body.usage else None,
                                    gen_ms=body.gen_ms, total_ms=body.total_ms,
                                    applied_parameters=body.applied_parameters.model_dump(exclude_none=True) if body.applied_parameters else None)
    if not finished:
        # A concurrent retry may have committed the same answer while the files were being written.
        saved = state.DB.execute("SELECT role, status, via, content FROM messages WHERE id = ? AND chat_id = ?",
                                 (message_id, chat_id)).fetchone()
        if saved is not None and tuple(saved) == expected:
            return {"id": message_id, "status": body.status}
        raise HTTPException(409, {"code": "state", "message": "этот ответ уже сохранён"})
    log.info("чат %s: ответ %s от браузера — %s", chat_id[:8], message_id[:8], body.status)
    return {"id": message_id, "status": body.status}


@router.post("/chats/{chat_id}/messages/{message_id}/choose", status_code=204)
async def choose_variant(chat_id: str, message_id: str, request: Request):
    """Переключатель «‹ 1 / 2 ›»: выбранным становится этот вариант последнего ответа (остальные — `unchosen`); его
    берут следующий ход, поиск, «Поделиться», экспорт и выгрузка истории. Идёт ответ — 409 `busy`; не вариант
    последнего ответа (прежние ответы новый ход зафиксировал) — 409 `state`."""
    _chat_row(request.state.user.id, chat_id)
    _busy(chat_id)
    user = _last_user(chat_id)
    after = (chat_id, user["created"], user["rowid"]) if user is not None else None
    if after is None or state.DB.execute(
            "SELECT 1 FROM messages WHERE id = ? AND chat_id = ? AND role = 'assistant' AND (created, rowid) > (?, ?)",
            (message_id, *after)).fetchone() is None:
        raise HTTPException(409, {"code": "state", "message": "этот ответ уже не выбрать"})
    state.DB.execute("UPDATE messages SET unchosen = (id != ?) WHERE chat_id = ? AND role = 'assistant'"
                     " AND (created, rowid) > (?, ?)", (message_id, *after))
    return Response(status_code=204)


@router.get("/chats/{chat_id}/messages/{message_id}/cleaner-sent")
async def cleaner_sent(chat_id: str, message_id: str, request: Request):
    """«Что получила модель»: сообщения последнего запроса хода через Cleaner со стороны провайдера (с заменами) —
    у Cleaner по `messages.cleaner_request` (`cleaner_route.sent`). Чужой диалог, ответ без запроса Cleaner — 404;
    журнал Cleaner удалён — 410 `journal_gone`. Текст не хранится в Studio и не попадает в ссылки и экспорт. Ответ
    общего подключения учётке без прав администратора — без системной части: в ней профиль администратора."""
    user = request.state.user
    _chat_row(user.id, chat_id)
    row = state.DB.execute("SELECT cleaner_request FROM messages WHERE id = ? AND chat_id = ? AND role = 'assistant'",
                           (message_id, chat_id)).fetchone()
    if row is None or not row["cleaner_request"]:
        raise _gone("такого сообщения нет")
    return await cleaner_route.sent(row["cleaner_request"], admin=bool(user.is_admin))


@router.post("/chats/{chat_id}/messages/{message_id}/alive", status_code=204)
async def answer_alive(chat_id: str, message_id: str, request: Request):
    """Признак жизни ответа, который читает браузер; ответ уже не идёт — 409, его вкладка перестаёт слать."""
    _chat_row(request.state.user.id, chat_id)
    if state.DB.execute("UPDATE messages SET alive_at = ? WHERE id = ? AND chat_id = ? AND role = 'assistant'"
                        " AND via = 'browser' AND status = 'streaming'",
                        (clock.NOW(), message_id, chat_id)).rowcount != 1:
        raise HTTPException(409, {"code": "state", "message": "этот ответ уже не идёт"})
    return Response(status_code=204)


@router.post("/chats/{chat_id}/nowait", status_code=204)
async def stop_waiting(chat_id: str, request: Request):
    """«Не ждать»: ответ, который ждёт карту (503 шлюза), кончается ошибкой GAVE_UP; уже не ждёт — 409 `state`
    (проверка и отмена — без await между ними: начавший читать модель ответ не оборвать)."""
    _chat_row(request.state.user.id, chat_id)
    waiting = [st for st in _chat_streams(chat_id) if st.card_wait is not None]
    if not waiting:
        raise HTTPException(409, {"code": "state", "message": "ответ уже не ждёт карту"})
    for st in waiting:
        st.gave_up = True
    await _cancel(waiting)
    return Response(status_code=204)


@router.post("/chats/{chat_id}/stop", status_code=204)
async def stop_turn(chat_id: str, request: Request, message_id: str | None = None):
    _chat_row(request.state.user.id, chat_id, write=False)
    _stop_unstarted({chat_id}, message_id)
    await _cancel([st for st in _chat_streams(chat_id) if message_id is None or st.message_id == message_id])
    return Response(status_code=204)


router.include_router(chat_dialogs.router)
router.include_router(chat_uploads.router)
