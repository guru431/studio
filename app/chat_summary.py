"""Оценка контекста и пересказ диалога."""
from fastapi import HTTPException
from fastapi import Request
import auth
import chat_skills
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


def _history_end(messages: list[dict]) -> int:
    """Индекс запроса пользователя, который должен остаться целиком."""
    return next((i for i in range(len(messages) - 1, -1, -1) if messages[i]["role"] == "user"), 0)


def _can_summarize(conn, messages, limit, ratio: float, extra: int, *, mcp_model=False) -> bool:
    """Ход поместится после пересказа: системное сообщение, сообщение хода, описания инструментов (`extra`
    токенов) и пересказ — в долю SUMMARY_THRESHOLD окна."""
    end = _history_end(messages)
    return ((mcp_model or (conn is not None and conn.proxied and not conn.cleaner)) and end > 1
            and core.estimate_tokens([messages[0], *messages[end:]], ratio) + extra + core.SUMMARY_TOKENS
            <= int((limit - core.RESERVE_TOKENS) * core.SUMMARY_THRESHOLD))


def _summary_batch(limit: int, ratio: float | None = None) -> int:
    """Знаков расшифровки в одном запросе пересказа: сам запрос тоже ограничен контекстом."""
    if ratio is None:
        ratio = core.DEFAULT_RATIO
    return (int((limit - core.RESERVE_TOKENS - core.SUMMARY_TOKENS - core.estimate_tokens([{"content": core.SUMMARY_NOTE}], ratio)) * ratio)
            - max(len(core.SUMMARY_END), len(core.SUMMARY_REPAIR)))


def _summary_turns(messages):
    """Резюме видит текст и выдержки, фото остаются в истории чата."""
    for item in messages:
        content = item["content"]
        if isinstance(content, list):
            content = "\n".join(p["text"] if p["type"] == "text" else "[image]" for p in content)
        yield f'{item["role"]}: {content}'


def _summary_plan(turns: list[dict], limit: int, rate: float, *, mcp_tool=None, seed="") -> "tuple[str, int] | None":
    transcript = "\n\n".join(_summary_turns(turns))
    batch = _summary_batch(limit, rate)
    if mcp_tool:
        plain, part, count = mcp_sections.chat_text_layout(mcp_tool)
        framing = len("Summary so far:\n\n\nTranscript:\n") + max(len(core.SUMMARY_END), len(core.SUMMARY_REPAIR))
        if plain is not None and len(transcript) <= batch and len(transcript) + len(seed) + framing <= plain:
            return transcript, batch
        head = max(len(seed), int(core.SUMMARY_TOKENS * rate)) + framing
        if plain is not None and batch + head > plain:
            capacity = max(plain, part * count if part is not None else (batch + head if count else 0))
            # MCP has no calibrated input ratio for this connection. Leave room for dense transcripts
            # and for the previous handoff in both the token window and the JSON schema.
            batch = min(_summary_batch(limit, min(rate, core.RATIO_RANGE[0])), capacity - head)
    return (transcript, batch) if batch > 0 and len(transcript) <= batch * core.SUMMARY_ROUNDS else None


async def _estimated(uid: int, row, body: "core.EstimateIn") -> dict:
    """Тело маршрута `estimate`: {"tokens", "limit"} для диалога `row` (его же отдаёт `compact_chat`)."""
    chat_id = row["id"]
    conn = core._chat_connection(uid, row["connection_id"])
    model = row["model"] or ""
    # уже отправленное или удалённое вложение (поле ещё не перерисовано) не считается, а не 404: оценка — подсказка;
    # скан, что ещё распознаётся, ходу пока не даст текста
    atts = [a for att_id in dict.fromkeys(body.attachment_ids) for a in state.DB.execute(
        "SELECT * FROM attachments WHERE id = ? AND user_id = ? AND message_id IS NULL", (att_id, uid))
        if a["kind"] != "document" or a["text"] is not None]
    limit = await core.model_window(conn, model) if conn is not None else None
    if row["mcp_model_sid"] is not None:
        limit = await mcp_sections.chat_model_window(uid, row["mcp_model_sid"], model)
    rate = core.ratio(conn, model)
    specs = await core._turn_specs(uid, row, conn, model, body.text, atts) if conn is not None and conn.proxied and not conn.cleaner else []
    spec = core.spec_tokens(specs, rate)
    cap = core._max_images(conn, model) if conn is not None else profiles.DEFAULT_MAX_IMAGES
    profiled = conn if conn is not None and (conn.proxied or not conn.shared) else None
    system = chat_system.base(uid, profiled, core._role(uid, row["role_id"]), row["project_id"])
    excerpts_enabled = conn is None or not conn.cleaner
    block = core.EXCERPT_GUESS if excerpts_enabled and knowledge.chat_kbs(uid, chat_id) else ""
    text = chat_skills.preview(uid, body.text, body.skill_id)

    def guess(cut):
        excerpts = dict.fromkeys(cut, core.EXCERPT_GUESS)
        messages = core.compose(chat_id, "", model, cap, excerpts)
        content = core._content(text, atts, excerpts)
        if messages and messages[-1]["role"] == "user":
            messages[-1]["content"] = core._merge(messages[-1]["content"], content)
        else:
            messages.append({"role": "user", "content": content})
        core._cap_images(messages, cap)
        # найденное по вопросу в документах истории (knowledge.for_turn) — ещё один блок в сообщении хода
        history = core.EXCERPT_GUESS if set(cut) - {a["id"] for a in atts} else ""
        return core._with_block(messages, block + history)

    if excerpts_enabled:
        docs = core._sent_documents(chat_id, "", model)
        docs += [a for a in atts if a["kind"] == "document" and a["text"]]
        _, messages = core._plan_excerpts(docs, system, limit, guess, rate, spec)
    else:
        messages = guess(())
    return {"tokens": core.estimate_tokens(chat_system.wrap(system, messages), rate) + spec, "limit": limit}


NO_COMPACT = {"code": "no_compact", "message": "сжатие истории — для моделей через сервер Studio или MCP"}
NOTHING_TO_COMPACT = "пересказывать нечего: последний ход остаётся целиком"


async def _summary_task(uid, row):
    chat_id, model, sid = row["id"], row["model"], row["mcp_model_sid"]
    core._busy(chat_id)
    if sid is None:
        return await _api_summary_task(uid, row)
    item, tool = await mcp_sections.check_chat_model(uid, sid, model)
    target = core._mcp_chat_endpoint(item)
    limit = await mcp_sections.chat_model_window(uid, sid, model)
    operations.check(uid)
    core._busy(chat_id)
    fresh = core._chat_row(uid, chat_id)
    current = mcp_client.row(uid, sid)
    if (fresh["mcp_model_sid"], fresh["model"]) != (sid, model) or core._mcp_chat_endpoint(current) != target:
        raise mcp_client.refused("Модель диалога изменилась — повторите сжатие", "changed")
    core._check_mcp_history(tool, core._attachments(chat_id))
    if core._transcript_consent(chat_id, target, model)[0]:
        raise HTTPException(409, {"code": "external", "message": "Подтвердите отправку расшифровки этой модели в чате"})
    if limit is None:
        raise HTTPException(409, {"code": "no_limit", "message": "Предел контекста модели MCP неизвестен"})
    return core.StreamTask(user_id=uid, chat_id=chat_id, message_id="", conn=None, model=model, messages=[],
                      mcp_model_sid=sid, mcp_model_target=target[2:], mcp_model_tool=tool,
                      limit=limit, listening=False, deadline=clock.NOW() + core.STREAM_TOTAL_SEC)


async def _api_summary_task(uid, row):
    chat_id = row["id"]
    conn = core._chat_connection(uid, row["connection_id"])
    if conn is None:
        raise HTTPException(409, {"code": "no_connection", "message": "выберите подключение диалога"})
    if not conn.proxied or conn.cleaner:
        raise HTTPException(409, NO_COMPACT)
    model = row["model"]
    if not model:
        raise HTTPException(409, {"code": "no_model", "message": "выберите модель диалога"})
    core._admit(uid, conn, model)
    if not core._consent_free(conn, model) and core._transcript_consent(chat_id, connections.chat_recipient(conn, model), model)[0]:
        raise core._external(conn)
    limit = await core.model_window(conn, model, sending=True)
    if limit is None:
        raise HTTPException(409, {"code": "no_limit", "message": "предел контекста модели неизвестен — сжимать не нужно"})
    operations.check(uid)
    core._busy(chat_id)
    fresh = core._chat_row(uid, chat_id)
    if fresh["connection_id"] != conn.id or fresh["model"] != model:
        raise HTTPException(409, {"code": "changed", "message": "Модель диалога изменилась — отправьте запрос заново"})
    current = core._chat_connection(uid, fresh["connection_id"])
    if current is None or connections.chat_recipient(current, model) != connections.chat_recipient(conn, model):
        raise HTTPException(409, {"code": "changed", "message": "Модель диалога изменилась — отправьте запрос заново"})
    core._admit(uid, current, model)
    if not core._consent_free(current, model) and core._transcript_consent(chat_id, connections.chat_recipient(current, model), model)[0]:
        raise core._external(current)
    return core.StreamTask(user_id=uid, chat_id=chat_id, message_id="", conn=current, model=model, messages=[],
                      limit=limit, ratio=core.ratio(current, model), thinking=False if sections.is_local(current, model) else None,
                      listening=False, deadline=clock.NOW() + core.STREAM_TOTAL_SEC)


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
    composed = core.compose(chat_id, upto, model, 0, excerpts=knowledge.heads(knowledge.big_attachments(chat_id)), ids=ids)
    turns, seed, _ = core._for_summary(chat_id, upto, composed, ids, keep_skill=keep_skill)
    if not turns:
        raise HTTPException(409, {"code": "nothing", "message": NOTHING_TO_COMPACT})
    plan = core._summary_plan(turns, st.limit, st.ratio, mcp_tool=st.mcp_model_tool, seed=seed)
    if plan is None:
        raise core._too_big(core.estimate_tokens(turns, st.ratio), st.limit)
    if st.mcp_model_sid is not None and mcp_client.row(uid, st.mcp_model_sid)["protected"]:
        state.DB.execute("UPDATE chats SET protected_used=1, web=0 WHERE id=?", (chat_id,))
    core.COMPACTING.add(chat_id)
    try:
        summary, words = await st._summarize(*plan, seed)
    finally:
        core.COMPACTING.discard(chat_id)
    if summary is None:
        core.log.info("чат %s: пересказ не составлен", chat_id[:8])
        if words == core.SUMMARY_BUSY:
            raise HTTPException(503, {"code": "card", "message": core.SUMMARY_BUSY})
        if words:
            raise HTTPException(502, {"code": "upstream", "message": words})
        raise HTTPException(502, {"code": "upstream", "message": core.SUMMARY_FAILED})
    return summary if keep_skill else st._retain_summary(summary, seed, turns)


async def compact_chat(chat_id: str, request: Request):
    """«Сжать сейчас» (спека п. 30): всё до последнего сообщения пользователя — в хранимый пересказ (`chats.summary`)
    из прежнего пересказа и сообщений после него (`summarize_dialog`); последний ход остаётся дословно. Итог —
    граница пересказа и новая оценка заполнения (`_estimated`). В журнал — только id."""
    uid = request.state.user.id
    row = core._chat_row(uid, chat_id)
    core._busy(chat_id)
    last = core._last_user(chat_id)
    before = last and state.DB.execute(
        "SELECT id FROM messages WHERE chat_id = ? AND unchosen = 0 AND (created, rowid) < (?, ?)"
        " ORDER BY created DESC, rowid DESC LIMIT 1", (chat_id, last["created"], last["rowid"])).fetchone()
    if not before or before["id"] == row["summary_upto"]:
        raise HTTPException(409, {"code": "nothing", "message": NOTHING_TO_COMPACT})
    summary = await summarize_dialog(uid, row, before["id"], request=request)
    operations.check(uid)
    row = core._chat_row(uid, chat_id)
    if state.DB.execute("SELECT 1 FROM messages WHERE id = ? AND chat_id = ?", (before["id"], chat_id)).fetchone() is None:
        raise HTTPException(409, {"code": "busy", "message": "диалог изменился во время сжатия — сожмите заново"})
    state.DB.execute("UPDATE chats SET summary = ?, summary_upto = ?, summary_at = ? WHERE id = ?",
                     (summary, before["id"], clock.NOW(), chat_id))
    core.log.info("чат %s: пересказ сохранён до %s", chat_id[:8], before["id"][:8])
    return {"summary_upto": before["id"], **await _estimated(uid, row, core.EstimateIn())}


# The route module also exposes these definitions to chat consumers. Load it after defining them.
import chat as core
