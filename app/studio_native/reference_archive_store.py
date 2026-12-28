"""Чтение порции выгрузки учётки и проверка прав при передаче."""
import json

from .reference_export_state import takeout_project
from .reference_record_pages import archive_parts, archive_protected, archive_sources
from .reference_takeout import (
    takeout_settings, takeout_chat, takeout_knowledge, takeout_transcripts,
    takeout_scans, takeout_voices, takeout_translations,
)


def archive_settings(db, user_id, list_memory):
    user = db.execute("SELECT login, name, theme, views, screen_lock, memory_on, translate_tone FROM users"
                      " WHERE id = ?", (user_id,)).fetchone()
    if user is None:
        return None
    data = {
        "connections": db.execute("SELECT id, name, kind, base_url FROM connections"
                                  " WHERE user_id = ? ORDER BY id", (user_id,)),
        "links": db.execute("SELECT section, connection_id, models FROM section_links"
                            " WHERE user_id = ? ORDER BY section, connection_id", (user_id,)),
        "defaults": db.execute("SELECT section, connection_id, model FROM section_defaults"
                               " WHERE user_id = ? ORDER BY section", (user_id,)),
        "presets": db.execute("SELECT * FROM presets WHERE user_id = ? ORDER BY created, id", (user_id,)),
        "roles": db.execute("SELECT * FROM chat_roles WHERE user_id = ? ORDER BY position, created, id", (user_id,)),
        "skills": db.execute("SELECT * FROM skills WHERE user_id = ? ORDER BY position, id", (user_id,)),
        "glossary": db.execute("SELECT term, translation FROM translate_glossary WHERE user_id = ? ORDER BY n",
                               (user_id,)),
    }
    return takeout_settings(user, data, list_memory(user_id))


def archive_chat(db, user_id, chat_id, files, protected):
    chat = db.execute("SELECT id, title, model, created, updated, protected_used, project_id FROM chats"
                      " WHERE id = ? AND user_id = ? AND deleted IS NULL", (chat_id, user_id)).fetchone()
    if chat is None:
        return None                                        # удалён (или в корзину) во время выгрузки
    if chat["protected_used"]:                             # сработал защищённый источник — только сведения диалога
        return takeout_chat(chat, files, (), (), ())

    def visible(rows):
        return (r for r in rows if not protected(user_id, r["media_id"]))

    attachments = db.execute(
        "SELECT id, message_id, kind, name, chars, text, media_id FROM attachments WHERE user_id = ?"
        " AND message_id IN (SELECT id FROM messages WHERE unchosen = 0 AND chat_id = ?) ORDER BY created, rowid",
        (user_id, chat_id))
    messages = db.execute("SELECT id, role, content, status, model, created, tools, reasoning,"
                          " reasoning_sec, todo, skill FROM messages"
                          " WHERE chat_id = ? AND unchosen = 0 ORDER BY created, rowid", (chat_id,))
    chat_media = db.execute("SELECT id, name, mime, size, created, media_id FROM chat_media"
                            " WHERE chat_id = ? AND user_id = ? AND deleted IS NULL"
                            " ORDER BY created, rowid", (chat_id, user_id))
    return takeout_chat(chat, files, visible(attachments), messages, visible(chat_media))


def archive_project(db, user_id, project, files, protected, enabled, list_memory):
    pid = project["id"]
    own = project["user_id"] == user_id
    entries = db.execute(
        "WITH RECURSIVE tree(id) AS (SELECT id FROM chat_project_files WHERE project_id=? AND user_id=?"
        " UNION SELECT f.parent_id FROM chat_project_files f JOIN tree ON f.id=tree.id WHERE f.parent_id IS NOT NULL)"
        " SELECT id,parent_id,name,media_id,source_section,user_id FROM chat_project_files"
        " WHERE project_id=? AND id IN tree ORDER BY created,id", (pid, user_id, pid))
    scope = None if project["inbox"] else pid
    visible = (row for row in entries if row["user_id"] != user_id or
               not protected(user_id, row["media_id"]))
    return takeout_project(user_id, project, visible, files, own and enabled(user_id, scope),
                           [] if not own or scope is None else list_memory(user_id, scope))


def archive_knowledge(db, user_id, rows, overlap):
    if not rows:
        return []
    documents = db.execute(
        "SELECT id, kb_id, name, chars, state, created FROM kb_documents"
        " WHERE user_id = ? AND deleted IS NULL AND kb_id IN (SELECT value FROM json_each(?))"
        " ORDER BY created, id", (user_id, json.dumps([r["id"] for r in rows]))).fetchall()
    chunks = db.execute("SELECT doc_id, n, text FROM kb_chunks WHERE doc_id IN (SELECT value FROM json_each(?))"
                        " ORDER BY doc_id, n", (json.dumps([r["id"] for r in documents]),))
    return takeout_knowledge(rows, documents, chunks, overlap)


def archive_related(db, kind, uid, rows, files, live):
    related = db.execute(*archive_parts(kind, uid, rows, live)) if rows else ()
    page = {"transcripts": takeout_transcripts, "scans": takeout_scans,
            "voices": takeout_voices, "translations": takeout_translations}[kind]
    return page(rows, files, related)


def archive_readable(db, uid, files, value, ids, chat, table, policy):
    if not files.readable():
        return False
    if ids and db.execute(*archive_sources(ids)).fetchone()[0] != len(ids):
        return False
    if chat and not value.get("protected") and db.execute(
            "SELECT 1 FROM chats WHERE id = ? AND protected_used = 1", (chat,)).fetchone():
        return False
    if table and value and db.execute(*archive_protected(table, uid, value, policy(table))).fetchone():
        return False
    return True
