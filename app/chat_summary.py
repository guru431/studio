"""Оценка контекста и пересказ диалога."""
import auth
import chat_context
import chat_core
import chat_limits
import chat_records
import chat_skills
import chat_stream
import chat_summary_plan
import chat_system
import clock
import connections
import knowledge
import mcp_client
import mcp_sections
import operations
import profiles
import sections
import state
from fastapi import HTTPException, Request


async def _estimated(uid: int, row, body: "chat_core.EstimateIn") -> dict:
    """Тело маршрута `estimate`: {"tokens", "limit"} для диалога `row` (его же отдаёт `compact_chat`)."""
    chat_id = row["id"]
    conn = chat_records._chat_connection(uid, row["connection_id"])
    model = row["model"] or ""
    # уже отправленное или удалённое вложение (поле ещё не перерисовано) не считается, а не 404: оценка — подсказка;
    # скан, что ещё распознаётся, ходу пока не даст текста
    atts = [a for att_id in dict.fromkeys(body.attachment_ids) for a in state.DB.execute(
        "SELECT * FROM attachments WHERE id = ? AND user_id = ? AND message_id IS NULL", (att_id, uid))
        if a["kind"] != "document" or a["text"] is not None]
    limit = await chat_context.model_window(conn, model) if conn is not None else None
    if row["mcp_model_sid"] is not None:
        limit = await mcp_sections.chat_model_window(uid, row["mcp_model_sid"], model)
    rate = chat_core.ratio(conn, model)
    specs = await chat_context._turn_specs(uid, row, conn, model, body.text, atts) if conn is not None and conn.proxied and not conn.cleaner else []
    spec = chat_context.spec_tokens(specs, rate)
    cap = chat_core._max_images(conn, model) if conn is not None else profiles.DEFAULT_MAX_IMAGES
    profiled = conn if conn is not None and (conn.proxied or not conn.shared) else None
    system = chat_system.base(uid, profiled, chat_core._role(uid, row["role_id"]), row["project_id"])
    excerpts_enabled = conn is None or not conn.cleaner
    block = chat_limits.EXCERPT_GUESS if excerpts_enabled and knowledge.chat_kbs(uid, chat_id) else ""
    text = chat_skills.preview(uid, body.text, body.skill_id)

    def guess(cut):
        excerpts = dict.fromkeys(cut, chat_limits.EXCERPT_GUESS)
        messages = chat_core.compose(chat_id, "", model, cap, excerpts)
        content = chat_core._content(text, atts, excerpts)
        if messages and messages[-1]["role"] == "user":
            messages[-1]["content"] = chat_core._merge(messages[-1]["content"], content)
        else:
            messages.append({"role": "user", "content": content})
        chat_core._cap_images(messages, cap)
        # найденное по вопросу в документах истории (knowledge.for_turn) — ещё один блок в сообщении хода
        history = chat_limits.EXCERPT_GUESS if set(cut) - {a["id"] for a in atts} else ""
        return chat_context._with_block(messages, block + history)

    if excerpts_enabled:
        docs = chat_context._sent_documents(chat_id, "", model)
        docs += [a for a in atts if a["kind"] == "document" and a["text"]]
        _, messages = chat_context._plan_excerpts(docs, system, limit, guess, rate, spec)
    else:
        messages = guess(())
    return {"tokens": chat_core.estimate_tokens(chat_system.wrap(system, messages), rate) + spec, "limit": limit}


NO_COMPACT = {"code": "no_compact", "message": "сжатие истории — для моделей через сервер Studio или MCP"}
NOTHING_TO_COMPACT = "пересказывать нечего: последний ход остаётся целиком"


async def _summary_task(uid, row):
    chat_id, model, sid = row["id"], row["model"], row["mcp_model_sid"]
    chat_core._busy(chat_id)
    if sid is None:
        return await _api_summary_task(uid, row)
    item, tool = await mcp_sections.check_chat_model(uid, sid, model)
    target = chat_records._mcp_chat_endpoint(item)
    limit = await mcp_sections.chat_model_window(uid, sid, model)
    operations.check(uid)
    chat_core._busy(chat_id)
    fresh = chat_core._chat_row(uid, chat_id)
    current = mcp_client.row(uid, sid)
    if (fresh["mcp_model_sid"], fresh["model"]) != (sid, model) or chat_records._mcp_chat_endpoint(current) != target:
        raise mcp_client.refused("Модель диалога изменилась — повторите сжатие", "changed")
    chat_records._check_mcp_history(tool, chat_core._attachments(chat_id))
    if chat_records._transcript_consent(chat_id, target, model)[0]:
        raise HTTPException(409, {"code": "external", "message": "Подтвердите отправку расшифровки этой модели в чате"})
    if limit is None:
        raise HTTPException(409, {"code": "no_limit", "message": "Предел контекста модели MCP неизвестен"})
    return chat_stream.StreamTask(user_id=uid, chat_id=chat_id, message_id="", conn=None, model=model, messages=[],
                      mcp_model_sid=sid, mcp_model_target=target[2:], mcp_model_tool=tool,
                      limit=limit, listening=False, deadline=clock.NOW() + chat_limits.STREAM_TOTAL_SEC)


async def _api_summary_task(uid, row):
    chat_id = row["id"]
    conn = chat_records._chat_connection(uid, row["connection_id"])
    if conn is None:
        raise HTTPException(409, {"code": "no_connection", "message": "выберите подключение диалога"})
    if not conn.proxied or conn.cleaner:
        raise HTTPException(409, NO_COMPACT)
    model = row["model"]
    if not model:
        raise HTTPException(409, {"code": "no_model", "message": "выберите модель диалога"})
    chat_records._admit(uid, conn, model)
    if not chat_records._consent_free(conn, model) and chat_records._transcript_consent(chat_id, connections.chat_recipient(conn, model), model)[0]:
        raise chat_records._external(conn)
    limit = await chat_context.model_window(conn, model, sending=True)
    if limit is None:
        raise HTTPException(409, {"code": "no_limit", "message": "предел контекста модели неизвестен — сжимать не нужно"})
    operations.check(uid)
    chat_core._busy(chat_id)
    fresh = chat_core._chat_row(uid, chat_id)
    if fresh["connection_id"] != conn.id or fresh["model"] != model:
        raise HTTPException(409, {"code": "changed", "message": "Модель диалога изменилась — отправьте запрос заново"})
    current = chat_records._chat_connection(uid, fresh["connection_id"])
    if current is None or connections.chat_recipient(current, model) != connections.chat_recipient(conn, model):
        raise HTTPException(409, {"code": "changed", "message": "Модель диалога изменилась — отправьте запрос заново"})
    chat_records._admit(uid, current, model)
    if not chat_records._consent_free(current, model) and chat_records._transcript_consent(chat_id, connections.chat_recipient(current, model), model)[0]:
        raise chat_records._external(current)
    return chat_stream.StreamTask(user_id=uid, chat_id=chat_id, message_id="", conn=current, model=model, messages=[],
                      limit=limit, ratio=chat_core.ratio(current, model), thinking=False if sections.is_local(current, model) else None,
                      listening=False, deadline=clock.NOW() + chat_limits.STREAM_TOTAL_SEC)


async def summarize_dialog(uid: int, row, upto: str, *, keep_skill: bool = False, request=None) -> str:
    """Пересказ диалога `row` (строка `chats` учётки `uid`) до сообщения `upto` включительно — механизм «Сжать
    сейчас» (п. 30) без записи: из действующего пересказа (`chats.summary`, его граница не позже `upto`) и сообщений
    после него, без шапки прежнего пересказа и текста последнего навыка (`_for_summary`; `keep_skill` — с ним:
    «Новый диалог с итогом» пересказывает и его). Допуски — как у хода:
    идёт ответ — 409 `busy`; прямое подключение и предпросмотр Cleaner — 409 `no_compact`; нет
    подключения — 409 `no_connection`; модель снята или принудительный Cleaner — `_admit`; расшифровка без
    подтверждения — 409 `external`; окно модели неизвестно — 409 `no_limit`; сменилась модель — 409 `changed`;
    пересказывать нечего — 409 `nothing`. Запрос ведёт StreamTask вне STREAMS тем же `_round` (через Cleaner —
    `cleaner_route`); на это время диалог — в COMPACTING. Ошибки модели — 503 `card`, 502 `upstream`, 413 `context`."""
    st = await _summary_task(uid, row)
    if request is not None:
        auth.recheck(request)
    chat_id, model = st.chat_id, st.model
    ids = []
    composed = chat_core.compose(chat_id, upto, model, 0, excerpts=knowledge.heads(knowledge.big_attachments(chat_id)), ids=ids)
    turns, seed, _ = chat_core._for_summary(chat_id, upto, composed, ids, keep_skill=keep_skill)
    if not turns:
        raise HTTPException(409, {"code": "nothing", "message": NOTHING_TO_COMPACT})
    plan = chat_summary_plan._summary_plan(turns, st.limit, st.ratio, mcp_tool=st.mcp_model_tool, seed=seed)
    if plan is None:
        raise chat_context._too_big(chat_core.estimate_tokens(turns, st.ratio), st.limit)
    if st.mcp_model_sid is not None and mcp_client.row(uid, st.mcp_model_sid)["protected"]:
        state.DB.execute("UPDATE chats SET protected_used=1, web=0 WHERE id=?", (chat_id,))
    chat_limits.COMPACTING.add(chat_id)
    try:
        summary, words = await st._summarize(*plan, seed)
    finally:
        chat_limits.COMPACTING.discard(chat_id)
    if summary is None:
        chat_limits.log.info("чат %s: пересказ не составлен", chat_id[:8])
        if words == chat_limits.SUMMARY_BUSY:
            raise HTTPException(503, {"code": "card", "message": chat_limits.SUMMARY_BUSY})
        if words:
            raise HTTPException(502, {"code": "upstream", "message": words})
        raise HTTPException(502, {"code": "upstream", "message": chat_limits.SUMMARY_FAILED})
    return summary if keep_skill else st._retain_summary(summary, seed, turns)


async def compact_chat(chat_id: str, request: Request):
    """«Сжать сейчас» (спека п. 30): всё до последнего сообщения пользователя — в хранимый пересказ (`chats.summary`)
    из прежнего пересказа и сообщений после него (`summarize_dialog`); последний ход остаётся дословно. Итог —
    граница пересказа и новая оценка заполнения (`_estimated`). В журнал — только id."""
    uid = request.state.user.id
    row = chat_core._chat_row(uid, chat_id)
    chat_core._busy(chat_id)
    last = chat_core._last_user(chat_id)
    before = last and state.DB.execute(
        "SELECT id FROM messages WHERE chat_id = ? AND unchosen = 0 AND (created, rowid) < (?, ?)"
        " ORDER BY created DESC, rowid DESC LIMIT 1", (chat_id, last["created"], last["rowid"])).fetchone()
    if not before or before["id"] == row["summary_upto"]:
        raise HTTPException(409, {"code": "nothing", "message": NOTHING_TO_COMPACT})
    summary = await summarize_dialog(uid, row, before["id"], request=request)
    operations.check(uid)
    row = chat_core._chat_row(uid, chat_id)
    if state.DB.execute("SELECT 1 FROM messages WHERE id = ? AND chat_id = ?", (before["id"], chat_id)).fetchone() is None:
        raise HTTPException(409, {"code": "busy", "message": "диалог изменился во время сжатия — сожмите заново"})
    state.DB.execute("UPDATE chats SET summary = ?, summary_upto = ?, summary_at = ? WHERE id = ?",
                     (summary, before["id"], clock.NOW(), chat_id))
    chat_limits.log.info("чат %s: пересказ сохранён до %s", chat_id[:8], before["id"][:8])
    return {"summary_upto": before["id"], **await _estimated(uid, row, chat_core.EstimateIn())}
