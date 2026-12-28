"""Эталон отбора файлов, индекса и корзины проектов диалогов."""
from .reference_agent_json import json_decode
from .reference_project_tree import project_preview


def project_member_preview(rows, chat_files, restricted, source_name):
    assets = {(row["user_id"], row["media_id"]) for row in rows if row["media_id"] is not None}
    assets.update((row["user_id"], row["id"]) for row in chat_files)
    hidden = restricted(assets)
    visible = (r for r in rows if r["media_id"] is None or (r["user_id"], r["media_id"]) not in hidden)
    names = (source_name(r["download_name"]) for r in chat_files if (r["user_id"], r["id"]) not in hidden)
    return project_preview(visible, names)


def project_folder_query(pid, parent, children, now):
    folders = [r["id"] for r in children if r["media_id"] is None]
    if not folders:
        return [], None
    return folders, (
        "WITH RECURSIVE tree(folder, id, user_id, media_id) AS ("
        " SELECT id, id, user_id, media_id FROM chat_project_files"
        " WHERE project_id = :pid AND parent_id IS :parent AND media_id IS NULL"
        " UNION ALL SELECT tree.folder, f.id, f.user_id, f.media_id FROM tree JOIN chat_project_files f"
        " ON f.parent_id = tree.id AND f.project_id = :pid WHERE tree.media_id IS NULL"
        " AND (f.expires_at IS NULL OR f.expires_at > :now))"
        " SELECT tree.folder, tree.user_id, tree.media_id, m.size FROM tree"
        " LEFT JOIN media m ON m.id = tree.media_id AND m.user_id = tree.user_id WHERE tree.id != tree.folder",
        {"pid": pid, "parent": parent, "now": now()})


def project_folder_hidden(uid, pid, rows, restricted, protected):
    hidden = restricted({(r["user_id"], r["media_id"]) for r in rows if r["media_id"]})
    query = None
    if any(r["media_id"] and r["user_id"] != uid for r in rows):
        query = ("SELECT DISTINCT user_id, media_id FROM (" + protected + ")"
                 " WHERE (user_id, media_id) IN (SELECT user_id, media_id FROM chat_project_files WHERE project_id = ? AND user_id <> ?)",
                 (pid, uid))
    return hidden, query


def project_pending_query(limit, pid, after, row):
    sql = ("SELECT f.seq, f.id, f.name, f.media_id, f.user_id FROM chat_project_files f"
           " JOIN chat_projects p ON p.id = f.project_id"
           " JOIN media m ON m.id = f.media_id AND m.user_id = f.user_id"
           " LEFT JOIN project_file_fts idx ON idx.rowid = f.seq"
           " JOIN users author ON author.id = f.user_id AND author.disabled = 0"
           " JOIN users owner ON owner.id = p.user_id AND owner.disabled = 0"
           " WHERE p.file_search = 1 AND idx.rowid IS NULL AND m.size BETWEEN 1 AND ?"
           " AND NOT EXISTS (SELECT 1 FROM project_index_failures bad WHERE bad.file_id=f.id AND bad.media_id=f.media_id)")
    if row is not None:
        return sql + " AND f.id = ? AND f.media_id = ? LIMIT 1", [limit, row["id"], row["media_id"]]
    if pid is None:
        return sql + " AND f.seq > ? ORDER BY f.seq LIMIT 1", [limit, after]
    return sql + " AND p.id = ? LIMIT 1", [limit, pid]


def project_index_writes(pid, enabled):
    queries = [("UPDATE chat_projects SET file_search = ? WHERE id = ?", (enabled, pid))]
    if not enabled:
        queries += [("DELETE FROM project_index_failures WHERE file_id IN (SELECT id FROM chat_project_files WHERE project_id = ?)", (pid,)),
                    ("DELETE FROM project_file_fts WHERE rowid IN (SELECT seq FROM chat_project_files WHERE project_id = ?)", (pid,))]
    return queries


def project_text_matches(rows, visible, protected, page):
    matches = {}
    for row in rows:
        if visible(row["user_id"], row["media_id"]) and not protected(row["user_id"], row["media_id"]):
            matches[row["id"]] = row
        if len(matches) > page:
            break
    return matches


def project_file_matches(pid, uid, matches, rows, tree_path, readable, page):
    items = [tree_path(pid, r) | {"text": r["excerpt"]} for r in matches.values()]
    for row in rows:
        if row["id"] not in matches and readable(uid, row["user_id"], row["media_id"]):
            items.append(tree_path(pid, row))
        if len(items) > page:
            break
    return items


def project_visible_files(rows, uid, readable):
    return [r for r in rows if r["media_id"] is None or readable(uid, r["user_id"], r["media_id"])]


def project_chat_rows(rows, visible, page):
    selected, cursor = rows, None
    if page and len(rows) > page:
        selected, cursor = rows[:page], rows[page - 1]["id"]
    return [r for r in selected if visible(r["user_id"], r["id"])], cursor


def project_deleted_query(pid, uid, owner, since, root):
    return ("SELECT t.*, m.size FROM project_file_trash t LEFT JOIN media m ON m.id=t.media_id"
            " WHERE t.project_id=? AND (t.actor=? OR ?) AND t.deleted>=?"
            " AND (? IS NULL OR t.root_id=?) ORDER BY t.deleted DESC, t.rowid",
            (pid, uid, owner == uid, since, root, root))


def project_trash_visible(uid, group, readable):
    return all(not r["media_id"] or readable(uid, r["user_id"], r["media_id"]) for r in group)


def project_restore_entry(row, root, parent, restored, item_id):
    dest = parent if row["id"] == root else restored.get(row["parent_id"])
    restored[row["id"]] = item_id
    return dest, [(item_id, sid) for sid in json_decode(row["sources"])]


def project_ttl_query(item_id, days, now):
    until = now + days * 86400 if days else None
    return until, ("UPDATE chat_project_files SET ttl_days=?, expires_at=? WHERE id=?", (days or None, until, item_id))


def chat_project_query(uid, pid, now, projects, visible, listing):
    if not listing:
        return "SELECT p.*, g.role" + projects + " WHERE p.id = :pid AND " + visible, {"uid": uid, "pid": pid, "now": now}
    return ("SELECT p.*, g.role, (SELECT count(*) FROM chat_project_members WHERE project_id = p.id)"
            " AS members, EXISTS (SELECT 1 FROM chat_project_pins"
            " WHERE user_id = :uid AND project_id = p.id) AS pinned" + projects + " WHERE " + visible +
            " ORDER BY p.inbox DESC, pinned DESC, p.created DESC, p.id", {"uid": uid, "now": now})


def chat_project_pin(pid, uid, pinned):
    sql = ("INSERT INTO chat_project_pins(project_id,user_id) VALUES (?,?) ON CONFLICT(project_id,user_id) DO NOTHING"
           if pinned else "DELETE FROM chat_project_pins WHERE project_id=? AND user_id=?")
    return sql, (pid, uid)


def chat_project_revoke(uid):
    return (("DELETE FROM chat_project_pins WHERE (project_id, user_id) IN ("
             " SELECT m.project_id, m.user_id FROM chat_project_members m JOIN chat_projects p"
             " ON p.id = m.project_id WHERE p.user_id = ?)", (uid,)),
            ("DELETE FROM chat_project_members WHERE project_id IN"
             " (SELECT id FROM chat_projects WHERE user_id = ?)", (uid,)))
