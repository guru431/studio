"""Базы знаний, жизненный цикл индекса и выдержки для пересказа."""
from .reference_agent_json import json_decode
from .reference_knowledge_tasks import knowledge_head
from .reference_knowledge_context import knowledge_linked, knowledge_private, knowledge_quota_query
from .reference_knowledge_queries import knowledge_quota
from .reference_knowledge_store import knowledge_catalog


def knowledge_setting(db, key):
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json_decode(row[0]) if row is not None and row[0] else None


def knowledge_attachment_private(db, doc, routed, protected):
    row = db.execute("SELECT d.attachment_id, c.protected_used, a.user_id, a.media_id FROM kb_documents d"
                     " LEFT JOIN attachments a ON a.id = d.attachment_id"
                     " LEFT JOIN messages m ON m.id = a.message_id LEFT JOIN chats c ON c.id = m.chat_id"
                     " WHERE d.id = ?", (doc,)).fetchone()
    return knowledge_private(row, routed, protected)


def knowledge_shared_catalog(db):
    rows = db.execute("SELECT * FROM knowledge_bases WHERE user_id IS NULL AND deleted IS NULL ORDER BY created, rowid")
    return knowledge_catalog(db, rows, True)


def knowledge_attachment_index(db, chat):
    rows = db.execute(
        "SELECT d.id, d.attachment_id FROM kb_documents d JOIN attachments a ON a.id = d.attachment_id"
        " WHERE d.deleted IS NULL AND a.message_id IN (SELECT id FROM messages WHERE chat_id = ?)", (chat,))
    return knowledge_linked(rows)


def knowledge_document_start(db, doc, name, k, hit):
    rows = db.execute("SELECT n, text FROM kb_chunks WHERE doc_id = ? ORDER BY n LIMIT ?", (doc, k))
    return knowledge_head(rows, doc, name, hit)


def knowledge_attachment_heads(db, ids, k):
    out = {}
    for attachment in ids:
        doc = knowledge_attachment_doc(db, attachment)
        if doc is None:
            continue
        chunks = db.execute("SELECT n, text FROM kb_chunks WHERE doc_id = ? ORDER BY n LIMIT ?", (doc["id"], k))
        out[attachment] = "\n\n".join(f"[кусок {n}]\n{text}" for n, text in chunks)
    return out


def knowledge_over_quota(db, owner, limits, text, original, secrets):
    usage = db.execute(*knowledge_quota_query(owner)).fetchone()
    return knowledge_quota(usage, limits, text, original, secrets)


def knowledge_index_state(db, status, doc):
    db.execute("UPDATE kb_documents SET state = ? WHERE id = ?", (status, doc))


def knowledge_has_queue(db):
    return db.execute("SELECT 1 FROM kb_documents WHERE state = 'queued' LIMIT 1").fetchone()


def knowledge_attachment_doc(db, attachment):
    return db.execute(
        "SELECT id, name FROM kb_documents WHERE attachment_id = ? AND deleted IS NULL",
        (attachment,)).fetchone()


def knowledge_release_docs(db, ids):
    return db.execute(
        "DELETE FROM kb_documents WHERE attachment_id IN (SELECT value FROM json_each(?))",
        (ids,)).rowcount


def knowledge_owned_base(db, kb, owner):
    return db.execute(
        "SELECT * FROM knowledge_bases WHERE id = ? AND user_id IS ? AND deleted IS NULL",
        (kb, owner)).fetchone()


def knowledge_live_doc(db, doc, kb):
    return db.execute(
        "SELECT * FROM kb_documents WHERE id = ? AND kb_id = ? AND deleted IS NULL",
        (doc, kb)).fetchone()


def knowledge_retry_index(db, doc):
    return db.execute("UPDATE kb_documents SET state = 'queued' WHERE id = ? AND state = 'error'", (doc,)).rowcount


def knowledge_purge_base(db, kb, uid):
    return db.execute("DELETE FROM knowledge_bases WHERE id = ? AND user_id IS ?", (kb, uid)).rowcount


def knowledge_purge_doc(db, doc, uid):
    return db.execute("DELETE FROM kb_documents WHERE id = ? AND user_id IS ?", (doc, uid)).rowcount


def knowledge_recycle_base(db, now, kb):
    db.execute("UPDATE knowledge_bases SET deleted = ? WHERE id = ?", (now, kb))


def knowledge_recycle_doc(db, now, doc):
    db.execute("UPDATE kb_documents SET deleted = ? WHERE id = ?", (now, doc))


def knowledge_active_chat(db, chat, uid):
    return db.execute("SELECT 1 FROM chats WHERE id = ? AND user_id = ? AND deleted IS NULL", (chat, uid)).fetchone()
