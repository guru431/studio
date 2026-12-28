"""Личный и общий каталог знаний, очередь эмбеддингов, ранжирование и отметки сроков."""
from .reference_document_queries import knowledge_index_queries, knowledge_document_query
from .reference_knowledge_queries import knowledge_bases_query, deadline_lookup, deadline_query
from .reference_knowledge_store import knowledge_catalog, knowledge_load_ranked
from .reference_knowledge_view import knowledge_visible, knowledge_documents
from .reference_knowledge_index import knowledge_attachment_index
from .reference_knowledge_material import knowledge_is_shared
from .reference_knowledge_tasks import knowledge_rerank
from .reference_evidence import record_page


def knowledge_worker_next(db):
    row = db.execute(knowledge_index_queries()["next"]).fetchone()
    return (row["id"], row["user_id"]) if row is not None else None


def knowledge_queue_missing(db, source, kick):
    if source() is not None and db.execute(knowledge_index_queries()["missing"]).rowcount:
        kick()


def knowledge_visible_ids(db, uid, admin, ids):
    return knowledge_visible(ids, db.execute(*knowledge_bases_query(uid, admin, "visible", ids)))


def knowledge_owner_bases(db, uid, admin):
    rows = db.execute(*knowledge_bases_query(uid, admin, "all", ()))
    return knowledge_catalog(db, rows, False)


def knowledge_available(db, uid, admin, chat):
    rows = db.execute(*knowledge_bases_query(uid, admin, "any", ()))
    return bool(rows.fetchone() or knowledge_attachment_index(db, chat))


def knowledge_document_views(db, id):
    return knowledge_documents(db.execute(*knowledge_document_query(id, False)))


def knowledge_vector_key(db, query, queries, cache, internal, source):
    if source(internal=internal) is None or cache.get("down"):
        return None
    check, _, args = queries
    if db.execute(check, args).fetchone():
        return "vector", query, internal


def knowledge_vector_matches(db, vector, queries, maximum):
    from .reference import nearest
    _, select, args = queries
    return nearest(vector, db.execute(select, args), maximum)


def knowledge_rank_candidates(db, words, similar, limits, cache, options, source):
    found = knowledge_load_ranked(db, words, similar, *limits)
    if found is None:
        return None
    vectors, internal = options
    src = source(internal=internal) if vectors else None
    return found, knowledge_rerank(found, src, cache)


def knowledge_record_page(db, uid, bases, body, today, read_text, maximum):
    query = deadline_lookup(uid, body.mode, body.shared)
    done = set(map(tuple, db.execute(*query))) if query else set()
    return record_page(bases, body, today, done, read_text, maximum)


def knowledge_mark_deadline(db, uid, id, kb, body):
    if body.shared and not knowledge_is_shared(db, kb):
        return None
    db.execute(*deadline_query(uid, id, body.key, body.shared, body.done))
    return {"done": body.done}
