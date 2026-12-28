"""Эталон копирования веток и работы с записями публичных снимков."""
from .reference_dialog_exports import dialog_copy_queries, dialog_copy_ids
from .reference_dialog_queries import fork_dialog_values, fork_bindings, fork_drafts
from .reference_dialog_rows import fork_references, draft_files
from .reference_share_activity import share_writes, share_view_writes, share_visitor_query


def dialog_draft_copies(db, uid, message, expected, columns, handlers):
    pending, now, new_id, card = handlers
    rows = db.execute("SELECT * FROM attachments WHERE user_id = ? AND message_id = ? ORDER BY created, rowid",
                      (uid, message)).fetchall()
    unread = draft_files(rows, expected)
    if unread is None:
        return "edit_stale"
    if unread and pending(uid, unread):
        return "not_ready"
    stamp = now()
    draft, values = fork_drafts(rows, [new_id().hex for _ in rows], uid, stamp, columns)
    _, insert = dialog_copy_queries(columns, None, None)
    db.executemany(insert, values)
    return [card(item) for item in draft]


def dialog_fork_base(db, uid, row, chat, title, now):
    db.execute("INSERT INTO chats(id, user_id, title, connection_id, model, mcp_model_sid, role_id, thinking, effort, mcp_ids,"
               " mcp_off, mcp_tools_off, protected_used, web, created, updated, seen, project_id, sampling)"
               " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
               fork_dialog_values(uid, chat, row, title, now))
    db.execute("INSERT INTO chat_kbs(chat_id, kb_id) SELECT ?, kb_id FROM chat_kbs WHERE chat_id = ?"
               " ORDER BY rowid", (chat, row["id"]))


def dialog_fork_history(db, uid, row, point, new, columns, uuid):
    messages, attachments = columns
    query, insert = dialog_copy_queries(messages, row["id"], point)
    rows = db.execute(*query).fetchall()
    ids = dialog_copy_ids(rows, uuid)
    db.executemany(insert, fork_bindings(rows, ids, new, None, messages))
    summary_upto = ids.get(row["summary_upto"])
    if row["summary"] is not None and summary_upto is not None:
        db.execute("UPDATE chats SET summary = ?, summary_upto = ?, summary_at = ? WHERE id = ?",
                   (row["summary"], summary_upto, row["summary_at"], new))
    if ids:
        query, insert = dialog_copy_queries(attachments, ids, None)
        files = db.execute(*query).fetchall()
        mapping = dialog_copy_ids(files, uuid)
        db.executemany(insert, fork_bindings(files, mapping, uid, ids, attachments))
        db.executemany("UPDATE messages SET tools = ? WHERE id = ?", fork_references(rows, ids, mapping))
    return len(rows)


def share_seal_existing(db, encrypt, placeholder):
    rows = db.execute("SELECT id, snapshot FROM chat_shares WHERE sealed IS NULL").fetchall()
    if not rows:
        return 0
    before = db.execute("PRAGMA secure_delete").fetchone()[0]
    db.execute("PRAGMA secure_delete = ON")
    try:
        for row in rows:
            db.execute("UPDATE chat_shares SET sealed = ?, snapshot = ? WHERE id = ? AND sealed IS NULL",
                       (encrypt(row["snapshot"]), placeholder, row["id"]))
    finally:
        db.execute(f"PRAGMA secure_delete = {int(before)}")
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return len(rows)


def share_store_snapshot(db, uid, share_id, source, current, sealed, publication):
    new, files = publication
    _, writes, bindings = share_writes(uid, share_id, source, current, sealed, new, files)
    for query in writes:
        db.execute(*query)
    db.executemany("INSERT INTO chat_share_files(share_id,media_id) VALUES(?,?)", bindings)


def share_reserve_attempt(db, now, ip_hash, limits, lookup, ticket, digest):
    view, lock, attempts, pins = limits
    db.execute("DELETE FROM chat_share_attempts WHERE until <= ?", (now,))
    db.execute("DELETE FROM chat_share_visitors WHERE expires <= ?", (now - view,))
    ip = db.execute("INSERT INTO chat_share_attempts(ip_hash,attempts,until) VALUES(?,1,?) ON CONFLICT(ip_hash)"
                    " DO UPDATE SET attempts = attempts + 1 RETURNING attempts", (ip_hash, now + lock)).fetchone()
    if ip[0] > attempts:
        return None
    row = lookup(digest(ticket))
    if row["attempt_until"] <= now:
        db.execute("UPDATE chat_shares SET attempts = 0, attempt_until = ? WHERE id = ?", (now + lock, row["id"]))
    elif row["attempts"] >= pins:
        return None
    reserved = db.execute("UPDATE chat_shares SET attempts = attempts + 1 WHERE id = ? RETURNING attempts",
                          (row["id"],)).fetchone()[0]
    return row, reserved


def share_release_attempt(db, sid, ip_hash, now, view, credentials):
    if credentials is None:
        db.execute("UPDATE chat_shares SET attempts = MAX(0, attempts - 1) WHERE id = ?", (sid,))
    else:
        db.execute("UPDATE chat_shares SET attempts = MAX(0, attempts - 1), views = views + 1, viewed = ?"
                   " WHERE id = ?", (now, sid))
    db.execute("UPDATE chat_share_attempts SET attempts = MAX(0, attempts - 1) WHERE ip_hash = ?", (ip_hash,))
    if credentials is not None:
        generate, digest = credentials
        token = generate()
        for query in share_view_writes(sid, digest(token), now, view):
            db.execute(*query)
        return token


def share_read_visitor(db, live, digest, now):
    row = db.execute(*share_visitor_query(live, digest, now, False)).fetchone()
    if row is None and db.execute(*share_visitor_query(live, digest, now, True)).fetchone():
        return "expired"
    return row
