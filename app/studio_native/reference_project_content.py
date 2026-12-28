"""Материалы проектов чата и базы знаний."""
import json

from .reference_knowledge_context import knowledge_intro_query
from .reference_knowledge_queries import knowledge_groups, knowledge_filter
from .reference_project_tree import available_project_name
from .reference_retrieval import knowledge_dates


def content_groups(db, kb_id, groups):
    def registered(ids):
        return db.execute("SELECT id FROM access_groups WHERE id IN (SELECT value FROM json_each(?))",
                          (json.dumps(ids),))

    clean, rules = knowledge_groups(kb_id, groups, registered)
    db.execute("DELETE FROM kb_rules WHERE kb_id = ?", (kb_id,))
    db.executemany("INSERT INTO kb_rules(kb_id, group_id) VALUES (?, ?)", rules)
    return clean


def content_chat_bases(db, chat_id, rows):
    db.execute("DELETE FROM chat_kbs WHERE chat_id = ?", (chat_id,))
    db.executemany("INSERT INTO chat_kbs(chat_id, kb_id) VALUES (?, ?)", rows)


def content_selection(db, docs, opts, uploaded, candidates):
    dates = knowledge_dates(db.execute(*knowledge_intro_query(docs)), docs, opts, uploaded)
    subset, limit, recent = knowledge_filter(opts, docs, dates, candidates)
    return dates, subset, limit, recent


def content_available_name(db, pid, parent, name, maximum):
    if not db.execute("SELECT 1 FROM chat_project_files WHERE project_id=? AND parent_id IS ? AND name_key=?",
                      (pid, parent, name.casefold())).fetchone():
        return name
    names = {row[0] for row in db.execute(
        "SELECT name_key FROM chat_project_files WHERE project_id=? AND parent_id IS ?", (pid, parent))}
    return available_project_name(name, names, maximum)


def content_preserve(db, row, uid, pid, item_id, title, create):
    copy_id, now, add = create
    add(copy_id, uid, pid, row["parent_id"], title, now(), row["media_id"], row["source_section"], row["mtime"])
    db.execute("INSERT INTO chat_project_mcp_sources(file_id,server_id)"
               " SELECT ?,server_id FROM chat_project_mcp_sources WHERE file_id=?", (copy_id, item_id))


def content_summary(db, chat, upto, summary, clock):
    if db.execute("SELECT 1 FROM messages WHERE id = ? AND chat_id = ?", (upto, chat)).fetchone() is None:
        return False
    db.execute("UPDATE chats SET summary = ?, summary_upto = ?, summary_at = ? WHERE id = ?",
               (summary, upto, clock(), chat))
    return True
