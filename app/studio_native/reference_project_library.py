"""Эталон операций в личных проектах чата."""
from .reference_project_tree import project_reparent
from .reference_project_listing import project_restore_entry, project_ttl_query


def project_tree_query(pid, target, now, children):
    fields = "f.*, m.size, m.mime, m.rel_path" if children else "f.*, m.rel_path, m.mime"
    where = "f.parent_id IS ?" if children else "f.id = ?"
    order = " ORDER BY f.media_id IS NOT NULL, f.name_key, f.id" if children else ""
    return (f"SELECT {fields} FROM chat_project_files f LEFT JOIN media m ON m.id = f.media_id"
            f" AND m.user_id = f.user_id WHERE f.project_id = ? AND {where}"
            " AND (f.expires_at IS NULL OR f.expires_at>?)" + order, (pid, target, now))


def project_preserve_members(db, uid, inbox, available, now):
    shared = db.execute(
        "SELECT f.* FROM chat_project_files f JOIN chat_projects p ON p.id=f.project_id"
        " JOIN media m ON m.id=f.media_id AND m.user_id=f.user_id"
        " WHERE p.user_id=? AND p.inbox=0 AND f.user_id!=? ORDER BY f.created,f.id", (uid, uid)).fetchall()
    for file in shared:
        pid = inbox(file["user_id"])
        name = available(pid, None, file["name"])
        db.execute("UPDATE chat_project_files SET project_id=?,parent_id=NULL,name=?,name_key=? WHERE id=?",
                   (pid, name, name.casefold(), file["id"]))
    rows = db.execute(
        "SELECT id, project_id, parent_id, user_id, name FROM chat_project_files"
        " WHERE project_id IN (SELECT DISTINCT f.project_id FROM chat_project_files f"
        " JOIN chat_projects p ON p.id = f.project_id WHERE f.user_id = ? AND (p.user_id != ? OR p.inbox = 1))"
        " ORDER BY name_key, id", (uid, uid)).fetchall()
    stamp = now()
    for row, target in project_reparent(rows, uid):
        pid = row["project_id"]
        name = available(pid, target, row["name"])
        db.execute("UPDATE chat_project_files SET parent_id = ?, name = ?, name_key = ? WHERE id = ?",
                   (target, name, name.casefold(), row["id"]))
        if target is not None:
            db.execute("UPDATE chat_project_files SET mtime = ? WHERE id = ? AND project_id = ? AND media_id IS NULL",
                       (stamp, target, pid))


def project_results(db, uid, folder, files, sid, now, handlers):
    pid, folder_id, title = folder
    available, new_id, add = handlers
    if not db.execute("SELECT 1 FROM chat_project_files WHERE id=? AND project_id=? AND media_id IS NULL",
                      (folder_id, pid)).fetchone():
        add(folder_id, uid, pid, None, available(pid, None, title), now)
    names = []
    for name, mid in files:
        existing = db.execute("SELECT id,name FROM chat_project_files WHERE project_id=? AND parent_id=? AND media_id=?",
                              (pid, folder_id, mid)).fetchone()
        if existing is None:
            name = available(pid, folder_id, name)
            file_id = new_id()
            add(file_id, uid, pid, folder_id, name, now, mid, "chat", now)
        else:
            file_id, name = existing
        if sid is not None:
            db.execute("INSERT OR IGNORE INTO chat_project_mcp_sources(file_id,server_id) VALUES(?,?)",
                       (file_id, sid))
        names.append(name)
    return names


def project_path_id(db, uid, pid, path, depth, normalize):
    parts = path.replace("\\", "/").split("/")
    if len(parts) > depth + 1:
        return None
    parent = None
    for index, name in enumerate(parts):
        row = db.execute("SELECT id, media_id FROM chat_project_files WHERE project_id=? AND parent_id IS ?"
                         " AND name_key=? AND user_id=?", (pid, parent, normalize(name).casefold(), uid)).fetchone()
        if not row or bool(row["media_id"]) != (index == len(parts) - 1):
            return None
        parent = row["id"]
    return parent


def project_restore_tree(db, pid, group, root, handlers, now):
    available, new_id, add = handlers
    original = group[0]
    parent = original["parent_id"]
    if parent and not db.execute("SELECT 1 FROM chat_project_files WHERE project_id=? AND id=?",
                                 (pid, parent)).fetchone():
        parent = None
    title = available(pid, parent, original["name"])
    restored = {}
    for row in group:
        item_id = new_id()
        dest, sources = project_restore_entry(row, root, parent, restored, item_id)
        name = title if row["id"] == root else available(pid, dest, row["name"])
        add(item_id, row["user_id"], pid, dest, name, row["created"],
            row["media_id"], row["source_section"], row["mtime"])
        if days := row["ttl_days"]:
            db.execute(*project_ttl_query(item_id, days, now())[1])
        db.executemany("INSERT OR IGNORE INTO chat_project_mcp_sources(file_id,server_id) VALUES (?,?)", sources)
    if parent is not None:
        db.execute("UPDATE chat_project_files SET mtime = ? WHERE id = ? AND project_id = ? AND media_id IS NULL",
                   (now(), parent, pid))
    db.execute("DELETE FROM project_file_trash WHERE project_id=? AND root_id=?", (pid, root))
    return {"id": restored[root], "name": title, "parent": parent}


def project_search_queries(pid, query, match, now, indexed):
    text = ("SELECT f.*, snippet(project_file_fts, 0, '', '', ' … ', 28) AS excerpt"
            " FROM project_file_fts JOIN chat_project_files f ON f.seq = project_file_fts.rowid"
            " WHERE f.project_id = ? AND project_file_fts MATCH ? AND (f.expires_at IS NULL OR f.expires_at>?)"
            " ORDER BY rank, f.id", (pid, match, now)) if match else None
    names = ("SELECT * FROM chat_project_files WHERE project_id = ? AND media_id IS NOT NULL"
             " AND instr(name_key, ?) > 0 AND (expires_at IS NULL OR expires_at>?)"
             " ORDER BY name_key, id", (pid, query, now))
    status = ("SELECT f.id,f.name,f.media_id,m.size,idx.rowid,idx.text='',bad.file_id,f.user_id FROM chat_project_files f"
              " LEFT JOIN project_index_failures bad ON bad.file_id=f.id AND bad.media_id=f.media_id"
              " JOIN media m ON m.id=f.media_id AND m.user_id=f.user_id"
              " LEFT JOIN project_file_fts idx ON idx.rowid=f.seq WHERE f.project_id=?"
              " AND (f.expires_at IS NULL OR f.expires_at>?)", (pid, now)) if indexed else None
    return text, names, status


def project_index_write(current, text, is_protected, now):
    if current is None:
        return None
    if text is None:
        return ("INSERT OR REPLACE INTO project_index_failures(file_id,media_id,tried_at) VALUES (?,?,?)",
                (current["id"], current["media_id"], now()))
    if text and is_protected(current["user_id"], current["media_id"]):
        text = ""
    return "INSERT INTO project_file_fts(rowid, text) VALUES (?, ?)", (current["seq"], text)
