"""Черновики вложений, ссылки на распознавание и уборка пустых диалогов."""



def dialog_add_upload(db, uid, id, file, text, now, protected):
    kind, name, media = file
    chars = len(text or "")
    db.execute("INSERT INTO attachments(id, user_id, message_id, kind, name, media_id, text, chars, created, cleaner_used)"
               " VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)", (id, uid, kind, name, media, text, chars, now, protected))
    return {"id": id, "kind": kind, "name": name, "chars": chars, "media_id": media}


def dialog_rescan(db, uid, attachment):
    if db.execute("SELECT 1 FROM attachments WHERE id = ? AND user_id = ?", (attachment, uid)).fetchone() is None:
        return None
    return db.execute("SELECT id FROM scans WHERE user_id = ? AND attachment_id = ? AND deleted IS NULL"
                      " ORDER BY created DESC, rowid DESC LIMIT 1", (uid, attachment)).fetchall()


def dialog_sweep_uploads(db, now, ttl):
    db.execute("DELETE FROM chat_daily_usage WHERE created < ?", (now() - 7 * 86400,))
    return db.execute("SELECT * FROM attachments WHERE message_id IS NULL AND created < ?", (now() - ttl,)).fetchall()


def dialog_unread_uploads(db, chat, target):
    return [r["id"] for r in db.execute(
        "SELECT a.id FROM attachments a JOIN messages m ON m.id = a.message_id WHERE m.chat_id = ? AND m.unchosen = 0"
        " AND (m.created, m.rowid) < (?, ?) AND a.kind = 'document' AND a.text IS NULL",
        (chat, target["created"], target["rowid"]))]


def dialog_flag_upload(db, attachment):
    db.execute("UPDATE attachments SET cleaner_used = 1 WHERE id = ?", (attachment,))


def dialog_drop_upload(db, attachment):
    return db.execute("DELETE FROM attachments WHERE id = ? AND message_id IS NULL", (attachment,)).rowcount


def dialog_find_upload(db, attachment, uid):
    return db.execute("SELECT * FROM attachments WHERE id = ? AND user_id = ?", (attachment, uid)).fetchone()


def dialog_sweep_empty(db, cutoff):
    return db.execute(
        "DELETE FROM chats WHERE title IS NULL AND updated < ? AND NOT EXISTS (SELECT 1 FROM messages "
        "m WHERE m.chat_id = chats.id)",
        (cutoff,)).rowcount


def dialog_preview_guard(db, chat, uid):
    return db.execute(
        "SELECT protected_used FROM chats WHERE id = ? AND user_id = ? AND deleted IS NULL",
        (chat, uid)).fetchone()


def dialog_preview_file(db, chat, attachment, uid):
    return db.execute(
        "SELECT a.name, a.media_id, media.mime FROM attachments a JOIN messages msg ON msg.id = "
        "a.message_id JOIN media ON media.id = a.media_id AND media.user_id = a.user_id WHERE "
        "msg.chat_id = ? AND a.id = ? AND a.user_id = ?",
        (chat, attachment, uid)).fetchone()


def dialog_export_file(db, media, uid):
    return db.execute(
        "SELECT download_name,rel_path,size,created FROM media WHERE id=? AND user_id=?",
        (media, uid)).fetchone()
