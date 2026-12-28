"""Защищённые поля, оригиналы и фрагменты базы знаний."""
from .reference_binary import base64_text, base64_data
from .reference_agent_json import json_decode, json_encode
from .reference_knowledge_queries import knowledge_full, knowledge_reveal
from .reference_knowledge_view import knowledge_mask
from .reference_evidence import join_chunks


def knowledge_prepare(name, data, text, encrypt):
    text, secrets = knowledge_mask(text, name.lower().endswith(".xlsx"))
    return text, encrypt(base64_text(data)), encrypt(json_encode(secrets)) if secrets else None


def knowledge_visible_document(db, uid, doc, visible):
    row = db.execute("SELECT id, kb_id, name FROM kb_documents WHERE id=? AND deleted IS NULL AND kb_id IS NOT NULL",
                     (doc,)).fetchone()
    return row if row and visible(uid, [row["kb_id"]]) else None


def knowledge_read_text(db, doc, overlap):
    rows = db.execute("SELECT n,text FROM kb_chunks WHERE doc_id=? ORDER BY n", (doc,))
    return join_chunks(rows, overlap)


def knowledge_read_full(db, doc, name, overlap):
    row = db.execute("SELECT secrets IS NULL FROM kb_originals WHERE doc_id=?", (doc,)).fetchone()
    return knowledge_full(name, knowledge_read_text(db, doc, overlap), row)


def knowledge_decode_file(row, decrypt):
    return base64_data(decrypt(row[0]))


def knowledge_secret(row, number, decrypt):
    if row and row[0] and number > 0:
        return knowledge_reveal(json_decode(decrypt(row[0])), number)


def knowledge_exact_part(db, doc, part, subset, hit):
    row = db.execute("SELECT text FROM kb_chunks WHERE doc_id=? AND n=?", (doc, part)).fetchone()
    return [hit(subset[doc], part, row[0], 1, doc)] if row else []


def knowledge_original(db, doc):
    return db.execute("SELECT original FROM kb_originals WHERE doc_id=? AND secrets IS NULL", (doc,)).fetchone()


def knowledge_masked_fields(db, doc):
    return db.execute("SELECT secrets FROM kb_originals WHERE doc_id=?", (doc,)).fetchone()


def knowledge_page_marker(db, doc, part):
    return db.execute(
        "SELECT text FROM kb_chunks WHERE doc_id=? AND n<=? AND instr(text,'[стр. ') ORDER BY n DESC "
        "LIMIT 1",
        (doc, part)).fetchone()


def knowledge_is_shared(db, kb):
    return db.execute("SELECT 1 FROM knowledge_bases WHERE id=? AND user_id IS NULL", (kb,)).fetchone()
