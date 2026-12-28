"""Сеанс SSE, защита диалога, сохранение пересказа, запросов Cleaner и картинок результата."""
from .reference_stream_round import compacted_dialog
from .reference_cleaner_tickets import cleaner_identifier


def dialog_update_summary(db, task, boundary, ids, summary, head, now):
    task.messages = compacted_dialog(task.messages, boundary, head)
    task.history_end -= boundary - 1
    upto = ids[boundary - 2][-1]
    db.execute("UPDATE chats SET summary = ?, summary_upto = ?, summary_at = ? WHERE id = ?",
               (summary, upto, now(), task.chat_id))
    return upto


def dialog_store_request(db, task, found, value):
    if task.cleaner_chat and cleaner_identifier(found, 64):
        db.execute("UPDATE messages SET cleaner_request = ? WHERE id = ?",
                   (value(task.cleaner_chat, found, task.conn), task.message_id))


def dialog_can_search(db, chat, conn, allowed):
    row = db.execute("SELECT web, protected_used FROM chats WHERE id = ?", (chat,)).fetchone()
    return row is not None and bool(row[0]) and not row[1] and allowed(conn)


def dialog_protect(db, chat, task):
    db.execute("UPDATE chats SET protected_used = 1, web = 0 WHERE id = ?", (chat,))
    if task is not None:
        task.protected, task.tools = True, []
        task.mcp.lock()


def dialog_result_image(db, task, id, pair, now, saved, sees):
    name, media = pair
    db.execute("INSERT INTO attachments(id, user_id, message_id, kind, name, media_id, chars, created)"
               " VALUES (?, ?, ?, 'image', ?, ?, 0, ?)", (id, task.user_id, task.message_id, name, media, now))
    saved.append(pair)
    if sees:
        task.round_images.append(media)


def dialog_session_open(db, digest, now, locked):
    row = db.execute("SELECT u.disabled, s.expires FROM sessions s"
                     " JOIN users u ON u.id = s.user_id WHERE s.digest = ?", (digest,)).fetchone()
    return row is not None and not row["disabled"] and row["expires"] > now() and not locked(digest, "chat")


def dialog_image_count(db, message):
    return db.execute(
        "SELECT count(*) FROM attachments WHERE message_id = ? AND kind = 'image'",
        (message,)).fetchone()


def dialog_scan_state(db, scan):
    return db.execute("SELECT state FROM scans WHERE id = ?", (scan,)).fetchone()
