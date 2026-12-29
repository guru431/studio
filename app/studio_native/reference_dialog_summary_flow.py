"""Граница пересказа, разрешение на отправку истории и выбор последнего сообщения для продолжения."""
from .reference_dialog_inputs import dialog_last_skill
from .reference_dialog_messages import dialog_has_answer, dialog_latest_choice, dialog_before_turn
from .reference_dialog_queries_live import dialog_messages_in_order
from .reference_dialog_state import dialog_last_user, dialog_summary_prefix
from .reference_dialog_streaming import dialog_protect
from .reference_history import summary_turns


def dialog_summary_history(db, chat, upto, turns, ids, keep, template):
    rows = dialog_messages_in_order(db, chat, False)
    applied = dialog_summary_prefix(db, chat, rows, upto, template)
    skill = None if keep else dialog_last_skill(db, chat, ids[-1][-1] if ids and ids[-1] else upto)
    return summary_turns(turns, ids, applied, skill)


def dialog_summary_boundary(db, row):
    chat = row["id"]
    last = dialog_last_user(db, chat)
    before = last and dialog_before_turn(db, chat, last["created"], last["rowid"])
    if before and before["id"] != row["summary_upto"]:
        return before["id"]


def dialog_summary_api(uid, row, original, records, recipient):
    if original is not None and (row["connection_id"] != original[0].id or row["model"] != original[1]):
        return None
    conn = records._chat_connection(uid, row["connection_id"])
    if original is None:
        if conn is None:
            return "no_connection"
        if not conn.proxied or conn.cleaner:
            return "no_compact"
        if not row["model"]:
            return "no_model"
    elif conn is None or recipient(conn, original[1]) != recipient(original[0], original[1]):
        return None
    model = row["model"]
    records._admit(uid, conn, model)
    if not records._consent_free(conn, model) and records._transcript_consent(row["id"], recipient(conn, model), model)[0]:
        raise records._external(conn)
    return conn


def dialog_summary_mcp(uid, row, fresh, target, tool, checks):
    server, records, attachments = checks
    sid, model = row["mcp_model_sid"], row["model"]
    current = server(uid, sid)
    if (fresh["mcp_model_sid"], fresh["model"]) != (sid, model) or records._mcp_chat_endpoint(current) != target:
        return "changed"
    records._check_mcp_history(tool, attachments(row["id"]))
    if records._transcript_consent(row["id"], target, model)[0]:
        return "external"


def dialog_summary_material(db, uid, task, upto, keep, handlers):
    chat, knowledge, plan_for, too_big, server = handlers
    ident = task.chat_id
    ids = []
    composed = chat.compose(ident, upto, task.model, 0, excerpts=knowledge.heads(knowledge.big_attachments(ident)), ids=ids)
    turns, seed, _ = chat._for_summary(ident, upto, composed, ids, keep_skill=keep)
    if not turns:
        return None
    plan = plan_for(turns, task.limit, task.ratio, mcp_tool=task.mcp_model_tool, seed=seed)
    if plan is None:
        raise too_big(chat.estimate_tokens(turns, task.ratio), task.limit)
    if task.mcp_model_sid is not None and server(uid, task.mcp_model_sid)["protected"]:
        dialog_protect(db, ident, None)
    return plan, seed, turns


def dialog_fork_cleaner(uid, conn_id, get, denied):
    if conn_id is None:
        return False
    try:
        conn = get(uid, conn_id, gate=False)
    except denied:
        return False
    return conn.cleaner or conn.routed


def dialog_continue_target(db, uid, row, through):
    if dialog_has_answer(db, row["id"]) is None:
        return None
    if through(uid, row["connection_id"]):
        return False
    return dialog_latest_choice(db, row["id"])
