"""Выборка диалогов, подготовка истории, оценка контекста и запись идущего ответа."""
from .reference_dialog_queries import dialog_attachments_query, dialog_scans_query, dialog_list_query
from .reference_dialog_output import attachment_groups
from .reference_dialog_mutations import draft_query, dialog_history_query, dialog_patch_query
from .reference_dialog_state import dialog_summary_prefix
from .reference_dialog_rows import pending_scans, dialog_list
from .reference_turn_history import TurnHistory
from .reference_dialog_library import personal_project_query
from .reference_share_activity import pending_queries
from .reference_pause_store import pending_reminders
from .reference_turn_controls import turn_checkpoint
from .reference_turn import spec_tokens


def dialog_message_files(db, chat, page):
    query = dialog_attachments_query(chat, page)
    return attachment_groups(db.execute(*query)) if query else {}


def dialog_messages_in_order(db, chat, variants):
    return db.execute(*dialog_history_query(chat, variants)).fetchall()


def dialog_turn_snapshot(db, chat, upto, model, checks, template, formatters):
    atts = dialog_message_files(db, chat, None)
    rows = dialog_messages_in_order(db, chat, False)
    head = dialog_summary_prefix(db, chat, rows, upto, template)
    return TurnHistory(rows, atts, upto, model, checks, (head[0], head[2]) if head else None, formatters)


def dialog_pending_scans(db, uid, chat, uploads, target, removed, pending):
    history = db.execute(*dialog_scans_query(chat, target))
    return pending(uid, pending_scans(uploads, history, removed))


def dialog_visible_list(db, uid, projects, now, ttl, alive):
    projects.expire(now)
    rows = db.execute(*dialog_list_query(projects, uid, now, ttl))
    return dialog_list(rows, uid, projects.inbox, alive)


def dialog_apply_patch(db, uid, chat, changes, load):
    if changes:
        db.execute(*dialog_patch_query(chat, changes))
    return load(uid, chat)


def dialog_personal_project(db, task):
    row = db.execute(*personal_project_query(task.user_id, task.chat_id)).fetchone()
    if row is None:
        raise ValueError()
    return row[0]


def dialog_expire_pending(db, now, ttl, expire):
    expired, _ = pending_queries(now, ttl)
    for row in db.execute(*expired).fetchall():
        expire(row)


def dialog_dispatch_reminders(db, sent, timing, ttl, push):
    _, active = pending_queries(timing[0], ttl)
    pending_reminders(sent, db.execute(*active).fetchall(), timing, push)


def dialog_checkpoint(db, task, now, every):
    if query := turn_checkpoint(task, now, every):
        db.execute(*query)


def dialog_estimate_uploads(db, uid, ids):
    query = draft_query(uid, ids, True)
    return db.execute(*query).fetchall() if query else []


def dialog_estimate_context(snapshot, target, window, settings, modules, handlers):
    uid, row, body, atts = snapshot
    conn, model = target
    limit, rate, specs = window
    default_images, guess = settings
    chat, context, knowledge, skills = modules
    base, role, images = handlers
    spec = spec_tokens(specs, rate)
    cap = images(conn, model) if conn is not None else default_images
    profiled = conn if conn is not None and (conn.proxied or not conn.shared) else None
    system = base(uid, profiled, role(uid, row["role_id"]), row["project_id"])
    enabled = conn is None or not conn.cleaner
    block = guess if enabled and knowledge.chat_kbs(uid, row["id"]) else ""
    text = skills.preview(uid, body.text, body.skill_id)
    history = chat._turn_history(row["id"], "", model, cap)
    tokens = history.estimate(system, context._excerpt_limits(limit, rate, spec), (block, guess), (text, atts), enabled)
    return {"tokens": tokens, "limit": limit}
