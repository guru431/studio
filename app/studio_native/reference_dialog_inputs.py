"""Эталон отбора материалов для хода, моделей и вложений."""
from .reference_assistant_tools import skill_prefix
from .reference_conversation import attachment_view
from .reference_dialog_delivery import chat_photo_url
from .reference_dialog_mutations import dialog_skill_query
from .reference_dialog_rows import observed_ratio
from .reference_knowledge_context import chat_window_result, chat_fact_write
from .reference_share_views import conversation_links


def dialog_model_window(db, conn, model, options, response, current, now):
    manual, fallback = options
    read, listed = response
    if not current(conn):
        return manual if manual is not None else fallback
    known = None
    if listed is not None or not read and not conn.s06:
        known = db.execute("SELECT window FROM model_facts WHERE connection_id = ? AND model = ?",
                           (conn.id, model)).fetchone()
    window, changed = chat_window_result(manual, fallback, listed, read, conn.s06, known)
    if changed:
        db.execute(*chat_fact_write(conn.id, model, now(), listed, None))
    return window


def dialog_model_usage(db, conn, model, observed, params, current, now):
    minimum, bounds, blend = params
    ratio = observed_ratio(*observed, minimum, bounds)
    if ratio is not None and current(conn):
        row = db.execute("SELECT ratio FROM model_facts WHERE connection_id = ? AND model = ?",
                         (conn.id, model)).fetchone()
        db.execute(*chat_fact_write(conn.id, model, now(), ratio, (row, blend)))


def dialog_turn_question(db, chat, upto):
    row = db.execute("SELECT content FROM messages WHERE id = ? AND chat_id = ?", (upto, chat)).fetchone()
    if row is None:
        return "", set()
    own = {item[0] for item in db.execute("SELECT id FROM attachments WHERE message_id = ?", (upto,))}
    return row[0], own


def dialog_known_links(db, chat):
    messages = db.execute("SELECT role, content, tools FROM messages WHERE chat_id = ? AND unchosen = 0", (chat,))
    documents = db.execute("SELECT a.text FROM attachments a JOIN messages m ON m.id = a.message_id"
                           " WHERE m.chat_id = ? AND a.kind = 'document'", (chat,))
    return conversation_links(messages, documents)


def dialog_last_skill(db, chat, upto):
    target = db.execute("SELECT created, rowid FROM messages WHERE id = ? AND chat_id = ?", (upto, chat)).fetchone()
    return skill_prefix(db.execute(*dialog_skill_query(chat, target)).fetchone())


def dialog_photo_paths(uid, ids, lookup, path, missing):
    paths = {}
    for mid in ids:
        try:
            row = lookup(uid, mid)
            paths[mid] = path(row, False), row["mime"]
        except missing:
            paths[mid] = None, None
    return paths


def dialog_photo_data(paths):
    urls = {}
    for mid, (path, mime) in paths.items():
        try:
            data = path.read_bytes() if path is not None else None
        except FileNotFoundError:
            data = None
        urls[mid] = None if data is None else chat_photo_url(data, mime)
    return urls


def dialog_attachment_card(db, row, scans, sources, rescan, excerpts, lookup):
    pending, exists = [], False
    if row["kind"] == "document" and row["text"] is None:
        pending = lookup(row["user_id"], [row["id"]]) if scans is None else scans.get(row["id"], [])
    if row["source_transcript_id"] is not None:
        exists = (db.execute("SELECT 1 FROM transcripts WHERE id = ? AND user_id = ? AND deleted IS NULL",
                             (row["source_transcript_id"], row["user_id"])).fetchone() is not None
                  if sources is None else row["source_transcript_id"] in sources)
    return attachment_view(row, pending, rescan is not None and row["id"] in rescan,
                           excerpts is not None and row["id"] in excerpts, exists)


def dialog_artifact_request(db, chat, mid, content):
    if "```" not in content and "~~~" not in content and not content.lstrip().startswith("<"):
        return ""
    source = db.execute(
        "SELECT content FROM messages WHERE chat_id=? AND role='user' AND (created, rowid) < "
        "(SELECT created, rowid FROM messages WHERE chat_id=? AND id=?) ORDER BY created DESC, rowid DESC LIMIT 1",
        (chat, chat, mid)).fetchone()
    return source[0] if source else ""
