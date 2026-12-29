"""Повторная проверка хода, согласия на расшифровку и возобновление после карточки."""
from .reference_dialog_state import dialog_current
from .reference_dialog_messages import dialog_expire_browser, dialog_pending_card
from .reference_dialog_turns import dialog_model_changed, pending_answer
from .reference_share_activity import pending_status
from .reference_turn_start import turn_source_tools


def turn_current_dialog(db, uid, chat, write, projects, now):
    projects.expire(now())
    row = dialog_current(db, chat, uid)
    if row is not None and row["project_id"]:
        projects.access(uid, row["project_id"], write=write)
    return row


def turn_dialog_uploads(uid, row, conn, body, handlers):
    target, free, kept, attachments, validate = handlers
    chat = row["id"]
    edit = target(chat, body)
    files = [] if body.regenerate else free(uid, body.attachment_ids, protected=row["protected_used"],
                                            through_cleaner=conn.cleaner or conn.routed)
    saved = kept(body.edit, attachments(chat)) if edit is not None else []
    validate(body, files, saved, routed=conn.routed)
    return edit, files


def turn_current_route(uid, chat, body, files, target, handlers):
    conn, model, limit = target
    get, pair, messages, cleaner, options = handlers
    if conn.shared:
        fresh = get(uid, chat)
        if fresh["connection_id"] != conn.id or fresh["model"] != model:
            return None
        pair(uid, conn.id, model)
    preview = None
    if conn.cleaner:
        fresh = get(uid, chat)
        if fresh["connection_id"] != conn.id or fresh["model"] != model:
            raise cleaner.refused("Модель диалога изменилась: проверьте запрос ещё раз")
        request = messages(uid, chat, body, files, model, conn)
        preview = cleaner.take(body.cleaner_ticket, conn, chat, model, request)
        if preview.route == "local":
            model = preview.local_model
            limit = options(conn, "chat", model).get("context_window")
    return preview, model, limit, "server" if conn.proxied else "browser"


def turn_verify_request(uid, row, fresh, conn, body, files, handlers):
    connection, admit, trusted, free, target = handlers
    if dialog_model_changed(fresh, row, False) or connection(uid, fresh["connection_id"]) != conn:
        return "changed"
    admit(uid, conn, fresh["model"], fresh["mcp_ids"])
    if fresh["protected_used"] and not trusted(conn):
        return "protected"
    if files:
        files = free(uid, body.attachment_ids, protected=fresh["protected_used"],
                     through_cleaner=conn.cleaner or conn.routed)
    edit = target(fresh["id"], body)
    if edit is not None and (fresh["connection_id"] != row["connection_id"] or fresh["model"] != row["model"]):
        return "edit_stale"
    return edit, files


def turn_accept_user(db, chat, body, message, target, approval, handlers):
    edit, content, mark, files = message
    conn, via, model, now = target
    check, endpoint = approval
    write, variant, recipient, transcript = handlers
    if conn is not None:
        dialog_expire_browser(db, chat)
    if not body.regenerate:
        mid = write(chat, body, edit, content, mark, via, model, now, files)
    elif conn is None:
        mid = variant(chat)
    consent = None
    if check:
        if conn is not None:
            endpoint = recipient(conn, model)
        ask, consent = transcript(chat, endpoint, model, confirmed=body.external_ok)
        if ask:
            return None
    if body.regenerate and conn is not None:
        mid = variant(chat)
    return mid, consent


def turn_mcp_uploads(uid, row, body, item, model_tool, chat, handlers):
    controls, web, sources = handlers
    ident = row["id"]
    history = chat._attachments(ident)
    edit = chat._edit_target(ident, body)
    if edit is not None:
        history[edit["id"]] = chat._edit_files(body.edit, history)
    chat._check_mcp_history(model_tool, history)
    endpoint = chat._mcp_chat_endpoint(item)
    enabled = controls(model_tool)["mcp_ok"]
    protected = bool(row["protected_used"] or item["protected"])
    kinds, ids = turn_source_tools(uid, row, None, enabled, protected, web, sources)
    files = [] if body.regenerate else chat._free_attachments(uid, body.attachment_ids, protected=protected)
    saved = history.get(edit["id"], []) if edit is not None else []
    chat._validate_turn(body, files, saved)
    return edit, files, bool(files or history), endpoint, protected, kinds, ids


def turn_pending_input(db, ident, chat, body, rules, handlers):
    actions, now, ttl = rules
    expire, read = handlers
    pending = dialog_pending_card(db, ident, chat)
    status = pending_status(pending, body.action, actions, now, ttl)
    if status == "invalid":
        return "invalid"
    if status != "open":
        if status == "expired":
            expire(pending)
        return None
    payload = read(pending)
    if payload is None:
        return None
    answer = None
    if body.action == "answer":
        answer = pending_answer(payload["view"], body.answer)
        if answer is None:
            return "choice"
    return pending, payload, answer


def turn_pending_current(uid, fresh, row, conn, handlers):
    pair, token, changed, refused = handlers
    if dialog_model_changed(fresh, row, False):
        return False
    if conn is not None:
        if conn.shared:
            pair(uid, conn.id, row["model"])
        try:
            token(conn)
        except changed:
            return False
        except refused:
            pass
    return True
