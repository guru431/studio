"""Подготовка и запись хода модели MCP."""
from fastapi import HTTPException
import auth
import chat_skills
import chat_system
import clock
import json
import knowledge
import mcp_client
import mcp_sections
import mcp_sources
import operations
import protected_policy
import state
import uuid
import web


async def create_mcp_turn(uid, row, body, request):
    """MCP completion through the ordinary conversation and SSE lifecycle."""
    import chat as core
    import chat_pending

    chat_id, sid, model = row["id"], row["mcp_model_sid"], row["model"]
    item, model_tool = await mcp_sections.check_chat_model(uid, sid, model, attachments=bool(body.attachment_ids))
    limit = await mcp_sections.chat_model_window(uid, sid, model)
    auth.recheck(request)
    row = core._chat_row(uid, chat_id)
    if (row["mcp_model_sid"], row["model"]) != (sid, model):
        raise mcp_client.refused("Модель диалога изменилась — отправьте запрос заново", "changed")
    if row["protected_used"] and not protected_policy.mcp_model_trusted(mcp_client.row(uid, sid)):
        raise mcp_client.refused(core.PROTECTED_OUT, "protected")
    if receipt := core._turn_receipt(chat_id, body.request_id, body):
        return {"replayed": True, **receipt}
    core._busy(chat_id)
    history = core._attachments(chat_id)
    edit = core._edit_target(chat_id, body)
    if edit is not None:
        history[edit["id"]] = core._edit_files(body.edit, history)
    core._check_mcp_history(model_tool, history)
    endpoint = core._mcp_chat_endpoint(item)
    controls = mcp_sections.chat_controls(model_tool)
    protected = bool(row["protected_used"] or item["protected"])
    mcp_ok = controls["mcp_ok"]
    mcp_ids = mcp_sources.dialog_servers(uid, row, None) if mcp_ok else []
    kinds = web.tools_for(None, mcp_model=True) if mcp_ok and row["web"] and not protected else []
    atts = [] if body.regenerate else core._free_attachments(uid, body.attachment_ids, protected=protected)
    saved = history.get(edit["id"], []) if edit is not None else []
    core._validate_turn(body, atts, saved)
    if state.DB.execute("SELECT COUNT(*) FROM messages m JOIN chats c ON c.id = m.chat_id WHERE c.user_id = ?"
                        " AND m.via = 'server' AND m.status = 'streaming'", (uid,)).fetchone()[0] >= core.USER_STREAMS:
        raise HTTPException(429, {"code": "streams", "message": "Дождитесь завершения ответов в других диалогах"})
    operations.check(uid)
    scans = core._pending_scans(uid, chat_id, atts, edit, body.edit) if atts or history else []
    now, answer_id = clock.NOW(), uuid.uuid4().hex
    state.DB.execute("BEGIN")
    try:
        content, mark = chat_skills.apply(uid, body, edit)    # навык — в начале сообщения
        chat_pending.supersede(chat_id)
        if body.regenerate:
            user_mid = core._new_variant(chat_id)
        elif edit is not None:
            user_mid = edit["id"]
            core._trim_edit(chat_id, edit, body.edit)
            state.DB.execute("UPDATE messages SET content = ?, skill = ?, via = 'server', model = ? WHERE id = ?",
                             (content, mark, model, user_mid))
        else:
            user_mid = uuid.uuid4().hex
            state.DB.execute("DELETE FROM messages WHERE chat_id = ? AND unchosen = 1", (chat_id,))
            state.DB.execute("INSERT INTO messages(id, chat_id, role, content, skill, status, via, model, created)"
                             " VALUES (?, ?, 'user', ?, ?, 'done', 'server', ?, ?)",
                             (user_mid, chat_id, content, mark, model, now))
        for a in atts:
            if state.DB.execute("UPDATE attachments SET message_id = ? WHERE id = ? AND message_id IS NULL",
                                (user_mid, a["id"])).rowcount != 1:
                raise core._gone("вложения нет или оно уже отправлено")
        consent = None
        if atts or history:
            ask, consent = core._transcript_consent(chat_id, endpoint, model, confirmed=body.external_ok)
            if ask:
                raise HTTPException(409, {"code": "external",
                                          "message": f"Расшифровка уйдёт в MCP «{item['name']}» — подтвердите"})
        system = chat_system.base(uid, None, core._role(uid, row["role_id"]), row["project_id"])
        core._web_consent(chat_id, row, body.web_ok, now, kinds, mcp_ids)
        cut, search, messages = set(), False, []
        if not scans:
            kbs = bool(knowledge.chat_kbs(uid, chat_id))
            cut, context = core._excerpt_plan(uid, chat_id, user_mid, model, core._max_images(None, model), system, limit,
                                              kbs, vectors=knowledge.vectors_for(None, protected=protected))
            wrapped = chat_system.wrap(system, context)
            tokens = core.estimate_tokens(wrapped)
            if (limit is not None and tokens > limit - core.RESERVE_TOKENS
                    and not core._can_summarize(None, wrapped, limit, core.DEFAULT_RATIO, 0, mcp_model=True)):
                raise core._too_big(tokens, limit)
            search = bool(cut) or kbs
            messages = [] if search else wrapped
        state.DB.execute("INSERT INTO messages(id, chat_id, role, content, status, via, model, created, alive_at,"
                         " transcript_consent) VALUES (?, ?, 'assistant', '', 'streaming', 'server', ?, ?, ?, ?)",
                         (answer_id, chat_id, model, now, now, consent))
        core._record_turn(row, body, mark, user_mid, answer_id, now, protected)
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    sampling = json.loads(row["sampling"] or "{}")
    thinking, reasoning = core.reasoning_options(None, model, row, model_tool)
    params = {key: value for key, value in sampling.items() if key != "reasoning_effort"}
    params.update({key: value for key, value in reasoning.items() if value is not None})
    task = core.StreamTask(user_id=uid, chat_id=chat_id, message_id=answer_id, conn=None, model=model, messages=messages,
                      mcp_model_sid=sid, mcp_model_target=endpoint[2:], mcp_model_tool=model_tool, user_message_id=user_mid,
                      limit=limit,
                      tools=kinds, mcp_ids=mcp_ids, mcp_explicit=mcp_client.present(uid, row["mcp_ids"]),
                      known=core._known_links(chat_id) if kinds else {}, scans=scans, system=system, params=params,
                      sampling=sampling, cut=cut, search=search, thinking=thinking)
    return core._start_stream(task, user_mid, request)
