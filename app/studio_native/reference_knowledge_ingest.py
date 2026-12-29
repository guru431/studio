"""Источник эмбеддингов, чтение текстов и приём документов базы знаний."""
from array import array
import math
from .reference_knowledge_context import knowledge_source_ready
from .reference_knowledge_material import knowledge_read_text
from .reference_knowledge_store import knowledge_check_index
from .reference_knowledge_view import knowledge_pdf


def knowledge_active_source(src, internal, shared, blocked, trusted):
    if src is None:
        return None
    conn = shared(src["connection_id"])
    if knowledge_source_ready(conn, internal, blocked, trusted):
        return src, conn


def knowledge_unit_vector(values):
    if not isinstance(values, list) or not values or not all(type(v) in (float, int) for v in values):
        raise ValueError("shape")
    norm = math.hypot(*values) or 1.0
    if not math.isfinite(norm):
        raise ValueError("shape")
    return array("f", (v / norm for v in values)).tobytes()


def knowledge_ingest_text(name, data, documents, worker):
    if not name.lower().endswith(".pdf"):
        return documents.extract(name, data)
    if worker.enabled():
        pages = worker.run("kb_pdf", [(name, data)])
    else:
        pages = documents.pdf_page_texts(data)
    text = knowledge_pdf(pages)
    if not text:
        raise documents.DocumentError(documents.SCAN)
    return text


def knowledge_indexed_text(db, doc, state, size, overlap):
    if state in ("ready", "done") or knowledge_check_index(db, doc, size, overlap):
        return knowledge_read_text(db, doc, overlap)


def knowledge_search_scope(task, ids, knowledge, protected):
    uid, chat = task.user_id, task.chat_id
    if ids:
        scope = {"kb_ids": ids}
    else:
        chosen = knowledge.chat_kbs(uid, chat)
        scope = {"kb_ids": chosen or [b["id"] for b in knowledge.bases(uid)],
                 "attachment_ids": list(knowledge.big_attachments(chat))}
    internal = protected(uid, chat) or bool(task.conn and task.conn.routed)
    return scope, internal
