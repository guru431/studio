"""Эталон операций в хранилищах памяти и документов."""
from .reference_agent_json import json_encode
from .reference_conversation import memory_entry
from .reference_knowledge_context import (
    chat_memory_query, chat_memory_write, knowledge_document_writes, knowledge_chunk_query, knowledge_ranked_query,
)
from .reference_knowledge_queries import (
    knowledge_hit_ids, knowledge_reference, knowledge_scope_query, knowledge_search_queries,
)
from .reference_knowledge_tasks import knowledge_rows, knowledge_complete, knowledge_attached, knowledge_vectors
from .reference_knowledge_view import knowledge_base, knowledge_documents, knowledge_candidates
from .reference_retrieval import hit_references


def chat_memory_save(db, uid, project, raw, limits, handlers):
    size, maximum = limits
    new_id, encrypt, now = handlers
    text = memory_entry(raw, size)
    if text is None:
        return None
    if db.execute(*chat_memory_query(uid, project, "count")).fetchone()[0] >= maximum:
        return False
    item_id = new_id()
    db.execute(*chat_memory_write(uid, project, item_id, (encrypt(text), now())))
    return item_id


def knowledge_change_source(db, key, value, rebuild, update):
    db.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
               (key, json_encode(value) if value else ""))
    if rebuild:
        db.execute("UPDATE kb_chunks SET vector = NULL")
        return db.execute(update).rowcount
    return None


def knowledge_store_index(db, doc, text, size, vectors, source):
    rows = knowledge_rows(doc, text, *size)
    db.executemany("INSERT INTO kb_chunks(doc_id, n, text) VALUES (?, ?, ?)", rows)
    queued = vectors and source() is not None
    db.execute("UPDATE kb_documents SET state = ? WHERE id = ?", ("queued" if queued else "ready", doc))
    return len(rows), queued


def knowledge_store_document(db, doc, parent, uid, fields, source, index):
    name, text, now, vectors = fields
    for query in knowledge_document_writes(doc, parent, uid, name, text, now, source):
        db.execute(*query)
    return index(doc, text, vectors)


def knowledge_check_index(db, doc, size, overlap):
    row = db.execute("SELECT d.chars, count(c.id), min(c.n), max(c.n) FROM kb_documents d"
                     " LEFT JOIN kb_chunks c ON c.doc_id = d.id WHERE d.id = ? GROUP BY d.id", (doc,)).fetchone()
    return knowledge_complete(row, size, overlap)


def knowledge_next_batch(db, doc, active, limit, source):
    if not db.execute(active, (doc,)).fetchone():
        return None
    found = source()
    if found is None:
        return False
    rows = db.execute("SELECT id, text FROM kb_chunks WHERE doc_id = ? AND vector IS NULL ORDER BY n LIMIT ?",
                      (doc, limit)).fetchall()
    if not rows:
        db.execute("UPDATE kb_documents SET state = 'ready' WHERE id = ?", (doc,))
        return None
    return found[0], rows, [row["text"] for row in rows]


def knowledge_commit_batch(db, found, rows, vectors, source):
    latest = source()
    if latest is None:
        return False
    if latest[0] == found:
        db.executemany("UPDATE kb_chunks SET vector = ? WHERE id = ?", knowledge_vectors(rows, vectors))
    return True


def knowledge_catalog(db, bases, groups):
    result = []
    for row in bases:
        docs = db.execute("SELECT * FROM kb_documents WHERE kb_id = ? AND deleted IS NULL ORDER BY created, rowid",
                          (row["id"],))
        rules = db.execute("SELECT group_id FROM kb_rules WHERE kb_id = ? ORDER BY group_id",
                           (row["id"],)) if groups else None
        result.append(knowledge_base(row, knowledge_documents(docs), rules))
    return result


def knowledge_linked_bases(db, uid, chat, visible):
    ids = [r[0] for r in db.execute("SELECT kb_id FROM chat_kbs WHERE chat_id = ? ORDER BY rowid", (chat,))]
    return visible(uid, ids) if ids else []


def knowledge_load_scope(db, uid, kbs, files, visible):
    allowed = visible(uid, kbs) if kbs else []
    sql, args = knowledge_scope_query(uid, allowed, files)
    return dict(db.execute(sql, args)) if sql else {}


def knowledge_search_words(db, match, docs, limit):
    bm25, queries = knowledge_search_queries(match, docs, limit)
    words = [r[0] for r in db.execute(*bm25)] if bm25 else []
    return words, queries


def knowledge_load_ranked(db, words, similar, k, maximum):
    ranked = knowledge_ranked_query(words, similar, k, maximum)
    if ranked is None:
        return None
    best, lookup = ranked
    return knowledge_candidates(best, db.execute(*lookup))


def knowledge_citations(db, hits, digest):
    if not hits:
        return []
    ids = json_encode(knowledge_hit_ids(hits))
    attachments = dict(db.execute("SELECT id, attachment_id FROM kb_documents WHERE attachment_id IS NOT NULL"
                                  " AND id IN (SELECT value FROM json_each(?))", (ids,)))
    return hit_references(hits, attachments, digest)


def knowledge_read_chunk(db, uid, chat, doc_id, n, visible, size):
    if doc_id.startswith("attachment:"):
        key = knowledge_reference(doc_id.removeprefix("attachment:"), n)
        if key is None:
            return None
        att_id, digest = key
        row = db.execute("SELECT a.name, a.text FROM attachments a JOIN messages m ON m.id = a.message_id"
                         " WHERE a.id = ? AND a.user_id = ? AND m.chat_id = ?", (att_id, uid, chat)).fetchone()
        return knowledge_attached(row, n, digest, *size)
    doc = db.execute("SELECT id, kb_id, attachment_id, user_id, name FROM kb_documents"
                     " WHERE id = ? AND deleted IS NULL", (doc_id,)).fetchone()
    query = knowledge_chunk_query(uid, chat, doc, n, visible)
    if query is None:
        return None
    row = db.execute(*query).fetchone()
    return None if row is None else {"doc": doc["name"], "n": n, "text": row["text"]}


def knowledge_create_base(db, owner, name, maximum, new_id, normalize, now):
    if owner is not None and db.execute(
            "SELECT count(*) FROM knowledge_bases WHERE user_id = ?", (owner,)).fetchone()[0] >= maximum:
        return None
    kb_id = new_id()
    db.execute("INSERT INTO knowledge_bases(id, user_id, name, created) VALUES (?, ?, ?, ?)",
               (kb_id, owner, normalize(name), now()))
    return db.execute("SELECT * FROM knowledge_bases WHERE id = ?", (kb_id,)).fetchone()
