"""Поисковая страница и чтение общих проектов чата."""
from .reference_history_queries import search_queries
from .reference_history_search import search_page, search_items
from .reference_record_pages import search_snippets
from .reference_record_visibility import search_metadata_queries, search_metadata
from .reference_chat_library import chat_member_preview, shared_dialog
from .reference_dialog_queries import project_member_queries
from .reference_project_listing import chat_project_revoke


def history_find(db, uid, body, query, scope, clauses, display):
    access, hidden, interval = scope
    titles, thumbnails, sections, mark, tokens, maximum = display
    previous, sql, args = search_queries(uid, body, query, access, hidden, interval, clauses)
    shown = {r[0] for r in db.execute(previous, args)} if previous else set()
    found = db.execute(sql, args)
    try:
        page, more = search_page(found, shown, body.limit)
    finally:
        found.close()
    queries = search_metadata_queries(page, uid, titles, thumbnails)
    details = search_metadata((db.execute(*plan) for plan in queries), uid, hidden, sections)
    snippets = dict(db.execute(*search_snippets(page, mark, tokens, query))) if query and page else {}
    return {"items": search_items(page, details, snippets, maximum), "more": more}


def project_history_read(db, uid, pid, chat):
    row = db.execute("SELECT title FROM chats WHERE id = ? AND project_id = ? AND deleted IS NULL"
                     " AND (protected_used = 0 OR user_id = ?)", (chat, pid, uid)).fetchone()
    if row is not None:
        messages = db.execute("SELECT role, content, skill FROM messages WHERE chat_id = ? AND unchosen = 0"
                              " AND (role = 'user' OR status IN ('done', 'stopped')) ORDER BY created, rowid", (chat,))
        return shared_dialog(row["title"], messages)


def project_history_preview(db, uid, pid, member, body, rules, preview):
    maximum, writable = rules
    count, page, params = project_member_queries(pid, member, body, maximum, writable)
    total = db.execute(count, params).fetchone()[0]
    dialogs = db.execute(page, params)
    files = preview(uid, pid)
    return chat_member_preview(dialogs, files, total, body.offset, maximum, body.role)


def project_history_save(db, uid, pid, fields, inbox, memory):
    db.execute("UPDATE chat_projects SET name = ?, description = ?, context = ?, memory_on = ?"
               " WHERE id = ? AND user_id = ?", (*fields, pid, uid))
    if inbox:
        db.execute("UPDATE users SET memory_on = ? WHERE id = ?", (memory, uid))


def project_history_revoke(db, uid):
    pins, members = chat_project_revoke(uid)
    db.execute(*pins)
    return db.execute(*members).rowcount


def project_history_expire(db, now):
    if not db.in_transaction and db.execute(
            "SELECT 1 FROM chat_project_members WHERE expires <= ? LIMIT 1", (now,)).fetchone():
        db.execute("DELETE FROM chat_project_members WHERE expires <= ?", (now,))
