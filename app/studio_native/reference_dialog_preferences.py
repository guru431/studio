"""Настройки моделей и получателей, контекст проекта и правки библиотек владельца."""
from .reference_dialog_delivery import dialog_controls, dialog_web_controls
from .reference_dialog_output import system_text
from .reference_dialog_rules import dialog_tool_support
from .reference_dialog_state import dialog_timezone
from .reference_dialog_turns import dialog_model_changed, dialog_profile_fields, dialog_source_flags
from .reference_library_templates import library_account_role, library_account_skill, library_edit_role, library_edit_skill
from .reference_reasoning import dialog_settings
from .reference_streaming import model_vision


def dialog_model_controls(uid, row, conn, card, selection, providers, checks):
    item, model_tool = selection
    sections, api, mcp, tools, sources, profiles, web = providers
    free, mcp_endpoint, transcript, thinking_mode, consent_state, role, needs_web, denied = checks
    model = row["model"] or ""
    out = dialog_source_flags(card, row, conn, conn is not None and sections.is_local(conn, model),
                              conn is not None and api.dropped(conn), conn is not None and free(conn, model))
    endpoint = api.chat_recipient(conn, model) if conn is not None else None
    if row["mcp_model_sid"] is not None:
        out["mcp_attachments"] = tools.chat_attachments(model_tool)
        try:
            endpoint = mcp_endpoint(mcp.row(uid, row["mcp_model_sid"]))
        except denied:
            endpoint = None
    out["external"] = (endpoint is not None and not out["transcript_consent_free"]
                       and transcript(row["id"], endpoint, model)[0])
    controls = tools.chat_controls(model_tool)
    dialog_web_controls(out, controls, item, conn, web)
    thinking = thinking_mode(conn, model) if conn is not None else controls["thinking_ok"]
    levels = list(profiles.EFFORTS) if conn is not None and profiles.effort_ok(conn) else controls["effort_levels"]
    ids = sources.dialog_servers(uid, row, conn)
    settings = dialog_settings(row, thinking, levels, ids, sources.ON)
    return dialog_controls(out, row, controls, settings, consent_state(uid, row), role(uid, row["role_id"]), needs_web)


def dialog_model_admit(uid, conn, model, ids, handlers):
    dropped, mcp, forced, pair = handlers
    if dropped(conn):
        return False
    if ids is not None and (not conn.proxied or conn.cleaner) and mcp.present(uid, ids):
        raise mcp.refused("MCP доступен для моделей через сервер, кроме Cleaner")
    forced(conn, "chat", model)
    if conn.shared:
        pair(uid, conn.id, model)
    return True


def dialog_model_vision(conn, model, settings, passport):
    if conn is None or conn.cleaner or conn.routed:
        return False
    configured = settings(conn, "chat", model).get("capabilities")
    if configured is not None:
        return "vision" in configured
    return model_vision(passport(conn), model)


def dialog_context_text(db, uid, context, labels, limits, handlers):
    conn, role, project_id = context
    today, now, profile_text, owned, memory = handlers
    zone = dialog_timezone(db, uid)[0]
    date = today(now(), zone)
    profile = profile_text(conn) if conn is not None else ""
    project = owned(uid, project_id) if project_id else None
    remembered = memory(uid, project_id if project_id and not (project and project["inbox"]) else None)
    return system_text(date, profile, role, project["context"] if project else None, remembered, labels, limits)


def dialog_select_model(uid, row, current, body, changes, target, handlers):
    pair, policy, mcp, busy, words = handlers
    if body.mcp_model_sid is not None:
        if dialog_model_changed(current, row, True):
            raise mcp.refused("Диалог изменился — выберите модель заново", "changed")
        if current["protected_used"] and not policy.mcp_model_trusted(mcp.row(uid, body.mcp_model_sid)):
            raise mcp.refused(words, "protected")
        busy(row["id"])
        changes.update(connection_id=None, model=body.model, mcp_model_sid=body.mcp_model_sid)
    else:
        conn_id, model = target
        conn, model = pair(uid, row["connection_id"] if conn_id is None else conn_id, model or row["model"])
        if row["protected_used"] and not policy.api_model_trusted(conn):
            raise mcp.refused(words, "protected")
        changes.update(connection_id=conn.id, model=model, mcp_model_sid=None)


def dialog_adjust_profile(uid, chat, body, changes, checks):
    get_role, get_chat, present, connection = checks
    if ("role_id" in body.model_fields_set and body.role_id is not None
            and get_role(uid, body.role_id) is None):
        return "role"
    changes.update(dialog_profile_fields(body))
    if "mcp_ids" in changes or "connection_id" in changes:
        row = get_chat(uid, chat)
        ids = body.mcp_ids if body.mcp_ids is not None else present(uid, row["mcp_ids"])
        conn = connection(uid, changes.get("connection_id", row["connection_id"]))
        if not dialog_tool_support(ids, changes, row, conn):
            return "tools"


def dialog_update_role(db, uid, ident, name, text, now):
    row = library_account_role(db, uid, ident)
    if row is not None:
        library_edit_role(db, row, name, text, now(), ident, False)
        return library_account_role(db, uid, ident)


def dialog_update_skill(db, uid, ident, body, now):
    if library_account_skill(db, uid, ident) is not None:
        library_edit_skill(db, body, ident, uid, now())
        return library_account_skill(db, uid, ident)
