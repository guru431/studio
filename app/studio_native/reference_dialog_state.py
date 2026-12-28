"""Снимок свойств диалога, проверка незавершённых ответов и выбор границы пересказа."""
from .reference_dialog_delivery import chat_answer_busy
from .reference_dialog_inputs import dialog_last_skill
from .reference_dialog_turns import chat_summary_head, chat_tool_rounds
from .reference_assistant_tools import saved_summary
from .reference_turn_material import active_summary_id


def dialog_current(db, chat, uid):
    return db.execute("SELECT * FROM chats WHERE id = ? AND user_id = ? AND deleted IS NULL", (chat, uid)).fetchone()


def dialog_summary_prefix(db, chat, rows, upto, template):
    row = db.execute("SELECT summary, summary_upto FROM chats WHERE id = ?", (chat,)).fetchone()
    stored = saved_summary(row, rows)
    boundary = active_summary_id(stored, rows, upto)
    if boundary is None:
        return None
    skill = dialog_last_skill(db, chat, boundary)
    prefix = chat_summary_head(stored[0], skill[1] if skill else None, template)
    return prefix, stored[0], stored[1], skill


def dialog_ratio(db, conn, model, default):
    if conn is None:
        return default
    row = db.execute("SELECT ratio FROM model_facts WHERE connection_id = ? AND model = ?", (conn.id, model)).fetchone()
    return row[0] if row is not None and row[0] is not None else default


def dialog_busy(db, chat, compact, streams, now, ttl):
    if chat in compact:
        return "compacting"
    if streams(chat):
        return "server"
    rows = db.execute("SELECT via, status, alive_at FROM messages WHERE chat_id = ? AND status = 'streaming'", (chat,))
    return chat_answer_busy(rows, now, ttl)


def dialog_round_limit(db, key, default, minimum, maximum):
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return chat_tool_rounds(row, default, minimum, maximum)


def dialog_active_ids(db, uid):
    return {r["id"] for r in db.execute("SELECT id FROM chats WHERE user_id = ? AND deleted IS NULL", (uid,))}


def dialog_create(db, uid, chat, project, pair, body, now):
    sampling = body.sampling.model_dump_json(exclude_none=True) if body.sampling else None
    db.execute("INSERT INTO chats(id, user_id, title, connection_id, model, created, updated, mcp_model_sid, seen,"
               " project_id, sampling, thinking) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (chat, uid, *pair, now, now, body.mcp_model_sid, now, project, sampling, body.thinking is not False))


def dialog_last_user(db, chat):
    return db.execute(
        "SELECT id, created, rowid, content FROM messages WHERE chat_id = ? AND role = 'user' ORDER BY "
        "created DESC, rowid DESC LIMIT 1",
        (chat,)).fetchone()


def dialog_set_round_limit(db, key, value):
    db.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = "
        "excluded.value",
        (key, value))


def dialog_return_to_inbox(db, inbox, chat, uid):
    db.execute("UPDATE chats SET project_id=? WHERE id=? AND user_id=?", (inbox, chat, uid))


def dialog_remove_empty(db, chat):
    return db.execute(
        "DELETE FROM chats WHERE id = ? AND NOT EXISTS (SELECT 1 FROM messages WHERE chat_id = ?)",
        (chat, chat)).rowcount


def dialog_mark_deleted(db, now, chat, uid):
    db.execute(
        "UPDATE chats SET deleted = ? WHERE id = ? AND user_id = ? AND deleted IS NULL",
        (now, chat, uid))


def dialog_owned(db, chat, uid):
    return db.execute("SELECT 1 FROM chats WHERE id = ? AND user_id = ?", (chat, uid)).fetchone()


def dialog_token_budget(db, tokens, uid):
    db.execute("UPDATE users SET chat_token_budget = ? WHERE id = ?", (tokens, uid))


def dialog_seen(db, now, chat, uid):
    db.execute("UPDATE chats SET seen = ? WHERE id = ? AND user_id = ?", (now, chat, uid))


def dialog_timezone(db, uid):
    return db.execute("SELECT timezone FROM users WHERE id = ?", (uid,)).fetchone()
