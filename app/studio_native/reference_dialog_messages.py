"""Сохранение ответа браузера, паузы и источники сообщений."""
from .reference_dialog_turns import browser_answer
from .reference_share_activity import pending_cards


def dialog_user_message(db, chat, message):
    return db.execute(
        "SELECT rowid, * FROM messages WHERE chat_id = ? AND id = ? AND role = 'user'",
        (chat, message)).fetchone()


def dialog_message(db, message, chat):
    return db.execute("SELECT * FROM messages WHERE id = ? AND chat_id = ?", (message, chat)).fetchone()


def dialog_expire_browser(db, chat):
    db.execute(
        "UPDATE messages SET status = 'error' WHERE chat_id = ? AND via = 'browser' AND status = "
        "'streaming'",
        (chat,))


def dialog_answer_sources(db, tools, answer):
    db.execute(
        "UPDATE messages SET tools = ? WHERE id = ? AND status = 'streaming'",
        (tools, answer))


def dialog_answer_status(db, answer):
    return db.execute(
        "SELECT m.status FROM messages m JOIN chats c ON c.id = m.chat_id WHERE m.id = ? AND c.deleted "
        "IS NULL",
        (answer,)).fetchone()


def dialog_browser_status(db, chat, message, body):
    row = db.execute("SELECT role, status, via, content FROM messages WHERE id = ? AND chat_id = ?",
                     (message, chat)).fetchone()
    return browser_answer(row, body) if row is not None else None


def dialog_open_cards(db, chat, now, ttl, expire, payload, fields):
    rows = db.execute("SELECT id, message_id, kind, view, created FROM chat_pending"
                      " WHERE chat_id = ? AND resolved IS NULL", (chat,)).fetchall()
    return pending_cards(rows, now, ttl, expire, payload, fields)


def dialog_expire_card(db, row, now, resolve, unanswer):
    if db.execute(f"UPDATE chat_pending SET {resolve}, outcome = 'expired' WHERE id = ? AND resolved IS NULL",
                  (now, row["id"])).rowcount == 1:
        unanswer(row["message_id"])


def dialog_request_text(db, task):
    text = getattr(task, "user_text", "")
    if user_mid := getattr(task, "user_message_id", None):
        row = db.execute("SELECT content FROM messages WHERE id = ? AND chat_id = ? AND role = 'user'",
                         (user_mid, task.chat_id)).fetchone()
        text = row[0] if row else ""
    return text


def dialog_cleaner_request(db, message, chat):
    return db.execute(
        "SELECT cleaner_request FROM messages WHERE id = ? AND chat_id = ? AND role = 'assistant'",
        (message, chat)).fetchone()


def dialog_browser_heartbeat(db, now, message, chat):
    return db.execute(
        "UPDATE messages SET alive_at = ? WHERE id = ? AND chat_id = ? AND role = 'assistant' AND via "
        "= 'browser' AND status = 'streaming'",
        (now, message, chat)).rowcount


def dialog_pending_card(db, pending, chat):
    return db.execute("SELECT * FROM chat_pending WHERE id = ? AND chat_id = ?", (pending, chat)).fetchone()


def dialog_visible(db, chat):
    return db.execute("SELECT 1 FROM chats WHERE id = ? AND deleted IS NULL", (chat,)).fetchone()


def dialog_document_titles(db, uid, message):
    return db.execute(
        "SELECT name FROM attachments WHERE user_id=? AND message_id=? AND kind='document'",
        (uid, message))


def dialog_message_sources(db, message, chat):
    return db.execute("SELECT tools FROM messages WHERE id = ? AND chat_id = ?", (message, chat)).fetchone()


def dialog_recent_skill(db, chat):
    return db.execute(
        "SELECT skill FROM messages WHERE chat_id = ? AND unchosen = 0 AND skill IS NOT NULL ORDER BY "
        "created DESC, rowid DESC LIMIT 1",
        (chat,)).fetchone()


def dialog_update_todo(db, todo, message):
    db.execute(
        "UPDATE messages SET todo = ? WHERE id = ? AND status = 'streaming'",
        (todo, message))


def dialog_has_answer(db, chat):
    return db.execute(
        "SELECT 1 FROM messages WHERE chat_id = ? AND role = 'assistant' AND unchosen = 0 AND status "
        "IN ('done', 'stopped') AND content <> '' LIMIT 1",
        (chat,)).fetchone()


def dialog_latest_choice(db, chat):
    return db.execute(
        "SELECT id FROM messages WHERE chat_id = ? AND unchosen = 0 ORDER BY created DESC, rowid DESC "
        "LIMIT 1",
        (chat,)).fetchone()


def dialog_new_transcript(db, chat, consent):
    return db.execute(
        "SELECT 1 FROM messages m JOIN attachments a ON a.message_id = m.id WHERE m.chat_id = ? AND "
        "a.source_transcript_id IS NOT NULL AND (? IS NULL OR m.created > ?) LIMIT 1",
        (chat, consent, consent)).fetchone()


def dialog_route_attachments(db, chat):
    db.execute(
        "UPDATE attachments SET cleaner_used = 1 WHERE cleaner_used = 0 AND message_id IN (SELECT id "
        "FROM messages WHERE chat_id = ?)",
        (chat,))


def dialog_recover_streams(db, interrupted):
    return db.execute(
        "UPDATE messages SET status = 'error', content = content || ? WHERE status = 'streaming' AND "
        "via = 'server'",
        (interrupted,)).rowcount


def dialog_before_turn(db, chat, created, rowid):
    return db.execute(
        "SELECT id FROM messages WHERE chat_id = ? AND unchosen = 0 AND (created, rowid) < (?, ?) "
        "ORDER BY created DESC, rowid DESC LIMIT 1",
        (chat, created, rowid)).fetchone()
