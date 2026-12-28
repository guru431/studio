"""Эталоны параметризованных запросов страниц, проектов и копий веток."""


def dialog_list_query(chat_projects, uid, now, ttl):
    columns = ("c.id, c.user_id, c.title, c.connection_id, c.model, c.updated, c.protected_used,"
               " c.mcp_model_sid, c.pinned, c.project_id, c.seen, c.rowid AS sort_id")
    return (
        "WITH visible AS MATERIALIZED (SELECT p.id, p.user_id, g.role" + chat_projects.PROJECTS +
        " WHERE " + chat_projects.VISIBLE + "), accessible AS ("
        f" SELECT {columns}, {chat_projects.DIALOG_WRITABLE} AS writable"
        f" FROM visible p JOIN chats c ON c.project_id = p.id WHERE {chat_projects.DIALOG_VISIBLE}"
        f" UNION ALL SELECT {columns}, 1 FROM chats c WHERE c.user_id = :uid AND c.project_id IS NULL AND c.deleted IS NULL)"
        " SELECT c.*, (SELECT MAX(created) FROM messages WHERE chat_id = c.id) AS last_message_at,"
        " m.role, m.status, m.via, m.alive_at, EXISTS (SELECT 1 FROM chat_pending p WHERE p.chat_id = c.id"
        " AND p.message_id = m.id AND p.resolved IS NULL AND p.created >= :since) AS asking"
        " FROM accessible c LEFT JOIN messages m ON m.rowid = (SELECT rowid FROM messages"
        " WHERE c.writable AND chat_id = c.id AND unchosen = 0 ORDER BY created DESC, rowid DESC LIMIT 1)"
        " ORDER BY c.updated DESC, c.sort_id DESC",
        {"uid": uid, "now": now, "since": now - ttl})


def dialog_page_query(chat_id, before, since, point):
    bound, args = "", [chat_id]
    if before is not None:
        if point is None:
            return None
        bound = " AND (created, rowid) < (?, ?)"
        args.extend(point)
    elif point is None:
        since = None
    return ("SELECT rowid, * FROM messages WHERE chat_id = ?" + bound +
            " ORDER BY created DESC, rowid DESC", args, since)


def dialog_attachments_query(chat_id, page):
    columns = "a.*"
    bounds, args = "", [chat_id]
    if page is not None:
        if not page:
            return None
        # Странице нужен признак наличия текста документа, а не сам текст.
        columns = ("a.id, a.message_id, a.kind, a.name, a.media_id, a.chars, a.source_transcript_id,"
                   " a.artifact_name, CASE WHEN a.text IS NOT NULL THEN 1 END AS text")
        bounds = " AND (m.created, m.rowid) BETWEEN (?, ?) AND (?, ?)"
        for item in (page[0], page[-1]):
            args.extend((item["created"], item["rowid"]))
    return (f"SELECT {columns}, media.mime AS mime, m.role AS message_role"
            " FROM attachments a JOIN messages m ON m.id = a.message_id"
            " LEFT JOIN media ON media.id = a.media_id AND media.user_id = a.user_id"
            f" WHERE m.chat_id = ?{bounds} ORDER BY a.created, a.rowid", args)


def dialog_scans_query(chat_id, target):
    earlier = " AND (m.created, m.rowid) <= (?, ?)" if target is not None else ""
    args = [chat_id, target["created"], target["rowid"]] if target is not None else [chat_id]
    return (
        "SELECT a.id FROM attachments a JOIN messages m ON m.id = a.message_id WHERE m.chat_id = ?"
        " AND a.kind = 'document'" + earlier, args)


def dialog_dependencies_query(uid, ids, scans):
    marks = ",".join("?" * len(ids))
    if scans:
        sql = (f"SELECT s.attachment_id, s.id, s.state, EXISTS (SELECT 1 FROM scan_pages p WHERE p.scan_id = s.id"
               f" AND p.state IN ('failed', 'waiting')) AS unread FROM scans s WHERE s.user_id = ? AND s.deleted IS NULL"
               f" AND s.attachment_id IN ({marks}) ORDER BY s.created, s.rowid")
    else:
        sql = f"SELECT id FROM transcripts WHERE user_id = ? AND deleted IS NULL AND id IN ({marks})"
    return sql, [uid, *ids]


def project_member_queries(pid, member, body, page, writable):
    params = {"pid": pid, "uid": member, "role": body.role, "size": page, "offset": body.offset}
    # Предпросмотр получает владелец проекта. Названия защищённых чатов участника ему недоступны.
    visible = ("WITH p AS (SELECT id, user_id, :role AS role FROM chat_projects WHERE id = :pid),"
               f" visible AS (SELECT c.title, {writable} AS writable, c.updated, c.rowid"
               " FROM p JOIN chats c ON c.project_id = p.id WHERE c.deleted IS NULL AND c.protected_used = 0)")
    return (visible + " SELECT count(*) FROM visible",
            visible + " SELECT title, writable FROM visible ORDER BY updated DESC, rowid DESC LIMIT :size OFFSET :offset",
            params)


def media_ordering(columns, sort, direction):
    key = columns[sort]
    order, after = ("ASC", ">") if direction == "asc" else ("DESC", "<")
    return key, f"{key} {order}, m.id {order}", after


def studio_files_query(template, ordering, uid, limit, selection, cursor):
    mid, after, section, project_id = selection
    key, order, later = ordering
    filters = []
    args = {"uid": uid, "limit": limit, "section": section}
    if mid:
        filters.append("m.id = :mid")
        args["mid"] = mid
    elif after:
        filters.append(f"({key}, m.id) {later} (:value, :after)")
        args.update(value=cursor[0], after=after)
    if section:
        filters.append("f.section = :section")
    if project_id:
        filters.append("f.project_id = :project")
        args["project"] = project_id
    where = "WHERE " + " AND ".join(filters) if filters else ""
    return (template.format(where=where, order=order), args)


def project_dialog_files_query(sources, ordering, uid, pid, cursor, limit, public_only):
    attached, protected = sources
    after, mid = cursor
    key, order, later = ordering
    return (
        "WITH attached AS NOT MATERIALIZED (" + attached + "), protected AS NOT MATERIALIZED ("
        + protected + "), visible AS ("
        " SELECT media.*, MAX(a.protected_used) AS protected FROM attached a JOIN media"
        " ON media.id = a.media_id AND media.user_id = a.user_id WHERE a.project_id = :pid AND a.deleted IS NULL"
        " AND ((NOT :public_only AND a.user_id = :uid) OR NOT EXISTS (SELECT 1 FROM protected hidden"
        " WHERE hidden.media_id = a.media_id AND hidden.user_id = a.user_id))"
        " AND (:mid != '' OR a.protected_used OR NOT EXISTS (SELECT 1 FROM chat_project_files f"
        " WHERE f.project_id = :pid AND f.media_id = a.media_id AND f.user_id = a.user_id AND f.source_section = 'chat'))"
        " GROUP BY media.id) SELECT * FROM visible m"
        f" WHERE (:mid = '' OR m.id = :mid) AND (:after = '' OR ({key}, m.id) {later}"
        f" (SELECT {key}, m.id FROM visible m WHERE m.id = :after)) ORDER BY {order} LIMIT :limit",
        {"uid": uid, "pid": pid, "after": after, "mid": mid, "limit": limit, "public_only": public_only})


def project_member_files_query(pid, now, protected):
    return (
        "WITH project_files AS MATERIALIZED (SELECT * FROM chat_project_files WHERE project_id = :pid),"
        " protected AS MATERIALIZED (SELECT DISTINCT user_id, media_id FROM (" + protected + ")"
        " WHERE user_id IN (SELECT user_id FROM project_files))"
        " SELECT f.parent_id, f.id, f.name, f.media_id, f.user_id FROM chat_project_files f"
        " LEFT JOIN media m ON m.id = f.media_id AND m.user_id = f.user_id"
        " LEFT JOIN protected p ON p.user_id = f.user_id AND p.media_id = f.media_id"
        " WHERE f.project_id = :pid AND (f.media_id IS NULL OR (m.id IS NOT NULL AND p.media_id IS NULL))"
        " AND (f.expires_at IS NULL OR f.expires_at>:now)"
        " ORDER BY f.media_id IS NOT NULL, f.name_key, f.id", {"pid": pid, "now": now})


def project_trash_queries(pid, selected):
    ids = [row["id"] for row in selected]
    marks = ",".join("?" * len(ids))
    tree = (
        "WITH RECURSIVE tree(root, id, depth) AS ("
        f" SELECT id, id, 0 FROM chat_project_files WHERE project_id = ? AND id IN ({marks})"
        " UNION ALL SELECT tree.root, f.id, tree.depth + 1 FROM chat_project_files f JOIN tree ON f.parent_id = tree.id"
        " WHERE f.project_id = ?) SELECT tree.root, f.*, (SELECT json_group_array(server_id)"
        " FROM chat_project_mcp_sources WHERE file_id=f.id) AS sources"
        " FROM tree JOIN chat_project_files f ON f.id=tree.id ORDER BY depth", [pid, *ids, pid])
    delete = f"DELETE FROM chat_project_files WHERE project_id = ? AND id IN ({marks})", [pid, *ids]
    return tree, delete


def fork_dialog_values(uid, chat_id, row, title, now):
    web = 0 if row["protected_used"] else row["web"]
    return (chat_id, uid, row["title"] if title is None else title, row["connection_id"], row["model"],
            row["mcp_model_sid"], row["role_id"], row["thinking"], row["effort"], row["mcp_ids"], row["mcp_off"],
            row["mcp_tools_off"], row["protected_used"], web, now, now, now, row["project_id"], row["sampling"])


def fork_bindings(rows, ids, owner, messages, columns):
    return [(ids[r["id"]], owner, (r["generation_origin"] or r["id"]) if messages is None else messages[r["message_id"]],
             *(r[c] for c in columns)) for r in rows]


def fork_drafts(rows, ids, uid, now, columns):
    items = [{**row, "id": ident, "created": now} for row, ident in zip(rows, ids, strict=True)]
    return items, [(r["id"], uid, *(r[c] for c in columns)) for r in items]
