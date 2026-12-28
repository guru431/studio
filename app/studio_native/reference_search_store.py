"""Обновление индекса FTS5 внутри транзакции сервера."""
from .reference_history_search import search_nfc
from .reference_record_visibility import index_document, search_index_writes


def search_rebuild(db, titles, normalized):
    for query in search_index_writes(titles, normalized):
        db.execute(*query)


def search_restore(db, section, item, titles, docs):
    delete, live, writes = index_document(section, item, titles, docs)
    db.execute(*delete)
    if db.execute(*live).fetchone():
        for query in writes:
            db.execute(*query)


def search_compose(db, flag):
    if db.execute("SELECT 1 FROM settings WHERE key = ?", (flag,)).fetchone() is not None:
        return 0
    stale = search_nfc(db.execute("SELECT id, section, item, part, user_id, model, created, body FROM search_docs"))
    for row in stale:
        db.execute("DELETE FROM search_docs WHERE id = ?", (row[0],))
        db.execute("INSERT INTO search_docs(id, section, item, part, user_id, model, created, body)"
                   " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", row)
    db.execute("INSERT INTO settings(key, value) VALUES (?, '1')", (flag,))
    return len(stale)
