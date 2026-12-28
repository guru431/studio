"""Эталон записи, изменения и удаления ходов. Транзакцию открывает сервер."""
from .reference_dialog_delivery import dialog_variant_choice
from .reference_dialog_mutations import (
    dialog_variant_writes, dialog_user_writes, dialog_answer_writes, dialog_delete_query,
    dialog_finish_query, dialog_move_query,
)
from .reference_dialog_turns import dialog_title


def dialog_invalidate_summary(db, chat, created, rowid):
    db.execute("UPDATE chats SET summary = NULL, summary_upto = NULL, summary_at = NULL WHERE id = ?"
               " AND summary_upto IS NOT NULL AND NOT EXISTS (SELECT 1 FROM messages m WHERE"
               " m.id = chats.summary_upto AND m.chat_id = chats.id AND (m.created, m.rowid) < (?, ?))",
               (chat, created, rowid))


def dialog_start_variant(db, chat, user):
    if user is None:
        return None
    dialog_invalidate_summary(db, chat, user["created"], user["rowid"])
    for query in dialog_variant_writes(chat, user):
        db.execute(*query)
    return user["id"]


def dialog_choose_variant(db, chat, message, user):
    queries = dialog_variant_choice(chat, message, user)
    if queries is None or db.execute(*queries[0]).fetchone() is None:
        return False
    db.execute(*queries[1])
    return True


def dialog_write_user(db, chat, target, payload, route, now, attachments):
    mid, edit, removed = target
    content, mark = payload
    if edit is not None:
        dialog_invalidate_summary(db, chat, edit["created"], edit["rowid"])
    changes = None if edit is None else (edit, removed)
    for query in dialog_user_writes(chat, mid, content, mark, route, now, changes):
        db.execute(*query)
    if not attachments:
        return True
    args = [(mid, entry["id"]) for entry in attachments]
    return db.executemany("UPDATE attachments SET message_id = ? WHERE id = ? AND message_id IS NULL",
                          args).rowcount == len(args)


def dialog_remove_turn(db, chat, target, now):
    start = target["created"], target["rowid"]
    following = db.execute("SELECT created, rowid FROM messages WHERE chat_id = ? AND role = 'user'"
                           " AND (created, rowid) > (?, ?) ORDER BY created, rowid LIMIT 1", (chat, *start)).fetchone()
    dialog_invalidate_summary(db, chat, *start)
    db.execute(*dialog_delete_query(chat, start, following))
    db.execute("UPDATE chats SET updated = ? WHERE id = ?", (now(), chat))


def dialog_save_turn(db, row, body, title_fields, messages, route, metadata):
    mark, maximum, fingerprint = title_fields
    now, consent, protected = metadata
    title = dialog_title(row["title"], body, mark, maximum)
    receipt = (body.request_id, fingerprint(body)) if body.request_id is not None else None
    for query in dialog_answer_writes(row["id"], messages, route, now, consent, (title, protected), receipt):
        db.execute(*query)


def dialog_receipt(db, chat, request_id, body, fingerprint):
    if request_id is None:
        return None
    receipt = db.execute("SELECT * FROM chat_turn_requests WHERE chat_id=? AND request_id=?",
                         (chat, request_id)).fetchone()
    if receipt is None:
        return None
    if body is not None and receipt["fingerprint"] != fingerprint(body):
        return "request_conflict"
    mid = receipt["assistant_message_id"]
    if db.execute("SELECT 1 FROM messages WHERE id=? AND chat_id=? AND unchosen = 0", (mid, chat)).fetchone() is None:
        return "request_gone"
    return {"user_message_id": receipt["user_message_id"], "assistant_message_id": mid}


def dialog_finalize(db, chat, mid, answer, thought, metrics, now):
    content, status, error = answer
    query = dialog_finish_query(mid, content, status, thought, error, metrics)
    done = db.execute(*query).rowcount == 1
    if done:
        db.execute("UPDATE chats SET updated = ? WHERE id = ?", (now(), chat))
    return done


def dialog_stream_limit(db, uid, limit):
    return db.execute("SELECT COUNT(*) FROM messages m JOIN chats c ON c.id = m.chat_id WHERE c.user_id = ?"
                      " AND m.via = 'server' AND m.status = 'streaming'", (uid,)).fetchone()[0] >= limit


def dialog_stop_unstarted(db, chats, message_id, streams, finish):
    for chat in chats:
        for row in db.execute("SELECT id FROM messages WHERE chat_id = ? AND via = 'server'"
                              " AND status = 'streaming'", (chat,)).fetchall():
            if row["id"] not in streams and (message_id is None or row["id"] == message_id):
                finish(row["id"], chat, "", "stopped")


def dialog_move_chats(db, uid, source, conn, model, trusted, present):
    rows = db.execute("SELECT id, mcp_ids, protected_used FROM chats WHERE user_id = ? AND deleted IS NULL"
                      " AND mcp_model_sid IS NULL AND connection_id IS ?", (uid, source)).fetchall()
    result, query = dialog_move_query(uid, conn, model, rows, trusted(conn), present)
    if query:
        db.execute(*query)
    return result


def dialog_purge_media(db, uid, chat):
    media = {r["media_id"] for r in db.execute(
        "SELECT a.media_id FROM attachments a JOIN messages m ON m.id = a.message_id WHERE m.chat_id = ?"
        " UNION SELECT media_id FROM chat_media WHERE chat_id = ?", (chat, chat))}
    db.execute("DELETE FROM chats WHERE id = ? AND user_id = ?", (chat, uid))
    return media
