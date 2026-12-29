"""Подготовка и запись хода модели MCP."""
from fastapi import HTTPException
import auth
import chat_skills
import chat_system
import clock
import knowledge
import mcp_client
import mcp_sections
import mcp_sources
import operations
import protected_policy
import state
import uuid
import web
from studio_native import core as native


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
    handlers = mcp_sections.chat_controls, web.tools_for, mcp_sources.dialog_servers
    edit, atts, attached, endpoint, protected, kinds, mcp_ids = native.turn_mcp_uploads(
        uid, row, body, item, model_tool, core, handlers)
    if native.dialog_stream_limit(state.DB, uid, core.USER_STREAMS):
        raise HTTPException(429, {"code": "streams", "message": "Дождитесь завершения ответов в других диалогах"})
    operations.check(uid)
    scans = core._pending_scans(uid, chat_id, atts, edit, body.edit) if attached else []
    now, answer_id = clock.NOW(), uuid.uuid4().hex
    with state.transaction(nested=False):
        content, mark = chat_skills.apply(uid, body, edit)    # навык — в начале сообщения
        chat_pending.supersede(chat_id)
        writers = core._write_user, core._new_variant, None, core._transcript_consent
        accepted = native.turn_accept_user(state.DB, chat_id, body, (edit, content, mark, atts),
                                           (None, "server", model, now), (attached, endpoint), writers)
        if accepted is None:
            raise HTTPException(409, {"code": "external",
                                      "message": f"Расшифровка уйдёт в MCP «{item['name']}» — подтвердите"})
        user_mid, consent = accepted
        system = chat_system.base(uid, None, core._role(uid, row["role_id"]), row["project_id"])
        core._web_consent(chat_id, row, body.web_ok, now, kinds, mcp_ids)
        context = knowledge, core._max_images, core._excerpt_plan, core._can_summarize
        budget = limit, core.DEFAULT_RATIO, 0, core.RESERVE_TOKENS
        cut, search, messages, _, tokens = native.turn_context_plan(
            (uid, chat_id, user_mid), (None, model, protected), (system, scans, kinds), budget, context, None)
        if tokens is not None:
            raise core._too_big(tokens, limit)
        core._record_turn(row, body, mark, user_mid, answer_id, now, protected, "server", model, consent)
    thinking, reasoning = core.reasoning_options(None, model, row, model_tool)
    sampling, params = native.turn_parameters({}, row["sampling"], reasoning, False)
    task = core.StreamTask(user_id=uid, chat_id=chat_id, message_id=answer_id, conn=None, model=model, messages=messages,
                      mcp_model_sid=sid, mcp_model_target=endpoint[2:], mcp_model_tool=model_tool, user_message_id=user_mid,
                      limit=limit,
                      tools=kinds, mcp_ids=mcp_ids, mcp_explicit=mcp_client.present(uid, row["mcp_ids"]),
                      known=core._known_links(chat_id) if kinds else {}, scans=scans, system=system, params=params,
                      sampling=sampling, cut=cut, search=search, thinking=thinking)
    return core._start_stream(task, user_mid, request)
