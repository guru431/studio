"""Эталон выборок для страницы диалога, файлов проекта и экспорта."""
from .reference_chat_library import project_file_bindings, project_trash_bindings
from .reference_conversation import conversation_page, scan_groups, attachment_views
from .reference_counters import chat_stats, prior_dialog
from .reference_dialog_delivery import dialog_prior_queries
from .reference_dialog_exports import (
    dialog_stats_queries, dialog_budget_query, dialog_file_queries, dialog_version_queries, dialog_archive_queries,
)
from .reference_dialog_mutations import draft_query, dialog_consent_query
from .reference_dialog_output import chat_archive_results
from .reference_dialog_queries import dialog_dependencies_query, dialog_page_query, project_trash_queries
from .reference_dialog_rows import usage_budget
from .reference_project_listing import project_folder_query, project_folder_hidden
from .reference_project_tree import project_totals
from .reference_reasoning import dialog_attachments
from .reference_reply_export import chat_archive_size
from .reference_versions import dialog_files, session_versions


def dialog_usage(db, uid, by, zone, period, projects, budget):
    names, runs = dialog_stats_queries(uid, by, *period, *projects)
    known = dict(db.execute(*names)) if names else {}
    out = chat_stats(db.execute(*runs), known, by, zone)
    if budget:
        tokens, today = db.execute(*dialog_budget_query(uid, *budget)).fetchone()
        out["budget"] = usage_budget(tokens, today)
    return out


def dialog_assets(db, chat, resolve):
    attached, stored, history = dialog_file_queries(chat)
    return dialog_files(db.execute(*attached), db.execute(*stored), chat, db.execute(*history).fetchall(), resolve)


def dialog_version_groups(db, chat, uid, maximum):
    recent, messages = dialog_version_queries(chat, uid, maximum)
    return session_versions(db.execute(*recent).fetchall(), db.execute(*messages), maximum)


def dialog_archive_plan(db, chat, uid, text, maximum, require, resolve):
    ids, attachments, media, history = dialog_archive_queries(chat, uid)
    require(uid, False, *(row[0] for row in db.execute(*ids)))
    local = list(map(tuple, db.execute(*attachments)))
    local.extend(map(tuple, db.execute(*media)))
    copies, results = chat_archive_results(db.execute(*history), resolve)
    local.extend(copies)
    return None if chat_archive_size(text, local) > maximum else (local, results)


def dialog_page_rows(db, chat, limit, before, since):
    point = None
    if before is not None or since is not None:
        point = db.execute("SELECT created, rowid FROM messages WHERE chat_id = ? AND id = ?"
                           " AND role = 'user' AND unchosen = 0", (chat, before if before is not None else since)).fetchone()
    query = dialog_page_query(chat, before, since, point)
    if query is None:
        return None
    sql, args, current = query
    return conversation_page(db.execute(sql, args), limit, current)


def dialog_prior_summary(db, chat, start, fields, running):
    messages, attachments = dialog_prior_queries(chat, start)
    return prior_dialog(db.execute(*messages), db.execute(*attachments), fields, running)


def dialog_attachment_views(db, uid, chat, atts, protected, handlers):
    running, large, kind = handlers
    rows, docs, linked = dialog_attachments(atts)
    scans, rescan, sources = {}, set(), set()
    if docs:
        scans, rescan = scan_groups(db.execute(*dialog_dependencies_query(uid, docs, True)), running)
    if linked:
        sources = {r[0] for r in db.execute(*dialog_dependencies_query(uid, linked, False))}
    excerpts = set(large(chat)) if docs else set()
    return attachment_views(rows, scans, sources, rescan, excerpts, protected, kind)


def dialog_open_uploads(db, uid, ids, protected, through_cleaner, require):
    query = draft_query(uid, ids, False)
    rows = db.execute(*query).fetchall() if query else []
    for row in rows:
        if row["id"] is None:
            return "gone"
        require(uid, protected, row["media_id"])
        if row["cleaner_used"] and not through_cleaner:
            return "cleaner"
    return rows


def dialog_transcript_consent(db, chat, endpoint, model, confirmed):
    last = db.execute("SELECT m.created, m.rowid FROM messages m JOIN attachments a ON a.message_id = m.id"
                      " WHERE m.chat_id = ? AND a.source_transcript_id IS NOT NULL ORDER BY m.created DESC, m.rowid DESC LIMIT 1",
                      (chat,)).fetchone()
    if last is None:
        return False, None
    recipient, query = dialog_consent_query(chat, endpoint, model, last)
    approved = confirmed or db.execute(*query).fetchone() is not None
    return not approved, recipient if approved else None


def project_bind_attachments(db, uid, message, saved, names, uuid, now):
    updates, attachments = project_file_bindings(uid, message, saved, names, [uuid().hex for _ in saved], now())
    db.executemany("UPDATE media SET download_name = ? WHERE id = ? AND user_id = ?", updates)
    db.executemany("INSERT INTO attachments(id,user_id,message_id,kind,name,media_id,chars,created,artifact_name)"
                   " VALUES (?,?,?,'document',?,?,0,?,?)", attachments)


def project_directory_sizes(db, uid, pid, parent, children, handlers, protected):
    now, restricted = handlers
    folders, query = project_folder_query(pid, parent, children, now)
    if query is None:
        return {}
    rows = db.execute(*query).fetchall()
    hidden, shared = project_folder_hidden(uid, pid, rows, restricted, protected)
    if shared:
        hidden.update(map(tuple, db.execute(*shared)))
    return project_totals(folders, rows, hidden)


def project_archive_tree(db, uid, pid, selected, now, handlers):
    require, uuid, touch = handlers
    tree, delete = project_trash_queries(pid, selected)
    rows = db.execute(*tree).fetchall()
    for row in rows:
        require(uid, row)
    archived = {r["id"]: uuid().hex for r in rows}
    db.executemany(
        "INSERT INTO project_file_trash(id, root_id, deleted, actor, project_id, user_id, parent_id, name,"
        " created, mtime, media_id, source_section, sources, ttl_days) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        project_trash_bindings(rows, archived, now, uid, pid))
    db.execute(*delete)
    touch(pid, selected[0]["parent_id"], now)


def project_expire_files(db, pid, now, visible, trash):
    if db.in_transaction:
        return
    candidates = db.execute("SELECT f.* FROM chat_project_files f"
                            " WHERE f.expires_at<=? AND f.media_id IS NOT NULL AND (? IS NULL OR f.project_id=?)"
                            " ORDER BY f.expires_at LIMIT 256", (now(), pid, pid)).fetchall()
    for row in candidates:
        if visible(row["user_id"], row["media_id"]):
            trash(row["user_id"], row["project_id"], [row])


def project_purge_trash(db, edge, referenced, queue):
    rows = db.execute("SELECT DISTINCT t.user_id, t.media_id, m.rel_path FROM project_file_trash t"
                      " JOIN media m ON m.id=t.media_id WHERE t.deleted < ?", (edge,)).fetchall()
    count = db.execute("DELETE FROM project_file_trash WHERE deleted < ?", (edge,)).rowcount
    for author, mid, path in rows:
        if not referenced(author, mid):
            queue(author, [(mid, path)])
            db.execute("DELETE FROM media WHERE user_id=? AND id=?", (author, mid))
    return count
