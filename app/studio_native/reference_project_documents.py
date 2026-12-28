"""Операции личного проекта, чтение дерева и запись результатов поиска."""
from .reference_chat_library import chat_project_card, chat_project_fields, chat_project_list
from .reference_dialog_assets import project_bind_attachments
from .reference_dialog_exports import project_file_write
from .reference_dialog_output import project_entries
from .reference_dialog_queries import project_dialog_files_query, project_member_files_query
from .reference_history_listing import project_history_expire, project_history_save
from .reference_project_catalog import (project_chat_folder, project_chat_matches, project_search_page,
                                        project_trash_groups)
from .reference_project_library import (project_index_write, project_results, project_search_queries,
                                        project_tree_query)
from .reference_project_listing import (chat_project_pin, chat_project_query, project_chat_rows,
                                        project_deleted_query, project_file_matches, project_index_writes,
                                        project_member_preview, project_pending_query, project_text_matches,
                                        project_trash_visible, project_ttl_query, project_visible_files)
from .reference_project_sharing import (dialog_folder_touch, dialog_project_create, dialog_project_grant,
                                        dialog_project_owner, dialog_results_count, dialog_results_project)
from .reference_project_tree import project_index


def project_access_read(db, uid, pid, now, filters, write, errors):
    project_history_expire(db, now)
    row = db.execute(*chat_project_query(uid, pid, now, *filters, False)).fetchone()
    if row is None:
        raise errors[0]()
    if write and row["user_id"] != uid and row["role"] != "editor":
        raise errors[1](403, {"code": "readonly", "message": "проект доступен только для чтения"})
    return row


def project_access_list(db, uid, now, filters, memory):
    project_history_expire(db, now)
    rows = db.execute(*chat_project_query(uid, None, now, *filters, True))
    return chat_project_list(rows, uid, memory(uid))


def project_pin_save(db, uid, pid, pinned, checks):
    check, access, missing = checks
    check(uid)
    if access(uid, pid)["inbox"]:
        raise missing()
    db.execute(*chat_project_pin(pid, uid, pinned))
    return {"pinned": pinned}


def project_save_card(db, uid, pid, body, create, clock, checks):
    memory, missing, error = checks

    def owner():
        row = dialog_project_owner(db, pid, uid)
        if row is None:
            raise missing()
        return row

    row = None if create else owner()
    fields = chat_project_fields(body, row["name"] if row is not None and row["inbox"] else None)
    if fields is None:
        raise error(422, {"code": "invalid", "message": "выберите другое название проекта"})
    if create:
        dialog_project_create(db, pid, uid, fields, clock())
    else:
        project_history_save(db, uid, pid, fields, row["inbox"], body.memory_on)
    row = owner()
    return chat_project_card(row, bool(row["inbox"]) and memory(uid))


def project_members_guard(db, uid, pid, now, missing):
    row = dialog_project_owner(db, pid, uid)
    if row is None or row["inbox"]:
        raise missing()
    project_history_expire(db, now())


def project_grant_member(db, uid, pid, body, terms, recipient, now):
    member = recipient(uid, body.login)
    expires = now() + terms[body.term] if body.term else None
    if dialog_project_grant(db, pid, member, body.role, expires):
        return member


def project_tree_read(db, pid, target, now, children):
    rows = db.execute(*project_tree_query(pid, target, now, children))
    return rows.fetchall() if children else rows.fetchone()


def project_tree_insert(db, scope, name, now, source, index):
    item, uid, pid, parent = scope
    db.execute(*project_file_write(item, uid, pid, parent, name, now, source))
    if parent is not None:
        dialog_folder_touch(db, now, parent, pid)
    if source[0] is not None:
        index(pid)


def project_chat_results(db, uid, chat, files, server, options, handlers):
    access, folder, title, now, error, protected = options
    row = dialog_results_project(db, chat, uid)
    if row is None or row["project_id"] is None:
        raise error(404, "gone", "проект диалога не найден")
    if row["protected_used"]:
        raise error(409, "protected", protected)
    pid = row["project_id"]
    access(uid, pid, write=True)
    return project_results(db, uid, (pid, folder(pid), title), files, server, now(), handlers)


def project_ready_count(db, uid, chat, message, checks):
    check, error, protected = checks
    check(uid)
    row = dialog_results_count(db, chat, uid, message)
    if row is None:
        raise error(409, "state", "ответ уже завершён")
    if row[0]:
        raise error(409, "protected", protected)
    return row[1]


def project_publish_files(db, uid, chat, message, saved, finalize, handlers):
    publish, uuid, now, error = handlers
    names = publish(uid, chat, saved)
    project_bind_attachments(db, uid, message, saved, names, uuid, now)
    if finalize is not None and not finalize():
        raise error(409, "state", "ответ уже завершён")
    return names


def project_dialog_files(db, uid, pid, sources, order, cursor, options):
    return db.execute(*project_dialog_files_query(sources, order, uid, pid, cursor, *options)).fetchall()


def project_member_documents(db, uid, pid, now, protected, handlers):
    chats, restricted, name = handlers
    rows = db.execute(*project_member_files_query(pid, now, protected)).fetchall()
    return project_member_preview(rows, chats(uid, pid, limit=-1, public_only=True), restricted, name)


def project_index_pending(db, limit, pid, after):
    return db.execute(*project_pending_query(limit, pid, after, None)).fetchone()


def project_index_complete(db, limit, row, text, protected, now):
    current = db.execute(*project_pending_query(limit, None, None, row)).fetchone()
    if query := project_index_write(current, text, protected, now):
        db.execute(*query)
        return text is None
    return False


def project_index_enabled(db, pid):
    project = (" AND id = ?", (pid,)) if pid is not None else ("", ())
    return bool(db.execute("SELECT 1 FROM chat_projects WHERE file_search" + project[0] + " LIMIT 1",
                           project[1]).fetchone())


def project_index_change(db, pid, enabled):
    for query in project_index_writes(pid, enabled):
        db.execute(*query)


def project_document_search(db, uid, pid, query, indexed, config, checks):
    page, folder, maximum, extensions = config
    pattern, now, visible, protected, tree, readable, chats = checks
    if not query:
        return {"items": [], "more": False, "complete": True}
    match = pattern(query) if indexed else None
    text, names, status = project_search_queries(pid, query, match, now(), indexed)
    matches = project_text_matches(db.execute(*text), visible, protected, page) if text else {}
    items = project_file_matches(pid, uid, matches, db.execute(*names), tree, readable, page)
    if len(items) <= page:
        rows = chats(uid, pid, limit=-1, sort="name", direction="asc")
        project_chat_matches(items, rows, query, visible, folder, page)
    counters = dict(pending=0, failed=0, unsupported=0, empty=0)
    if status:
        rows = (r for r in db.execute(*status) if readable(uid, r["user_id"], r["media_id"])
                and not protected(r["user_id"], r["media_id"]))
        counters = project_index(rows, maximum, extensions)
    return project_search_page(items, page, counters)


def project_folder_page(db, uid, pid, parent, cursor, config, helpers):
    page, folder = config
    chats, visible, kind, check, now, sizes, readable, results = helpers
    if parent == folder:
        after, sort, direction = cursor
        rows = chats(uid, pid, after=after, limit=page+1, sort=sort, direction=direction)
        shown, next_id = project_chat_rows(rows, visible, page)
        entries = project_entries(pid, shown, {}, None, True, kind)
        return {"entries": entries, "next": next_id}
    check(pid, parent)
    children = project_tree_read(db, pid, parent, now(), True)
    totals = sizes(uid, pid, parent, children)
    shown = project_visible_files(children, uid, readable)
    entries = project_entries(pid, shown, totals, results(pid), False, kind)
    if parent is None:
        files, _ = project_chat_rows(chats(uid, pid, limit=-1), visible, None)
        project_chat_folder(entries, files, folder)
    return {"entries": entries, "next": None}


def project_save_ttl(db, item, days, now):
    until, query = project_ttl_query(item, days, now)
    db.execute(*query)
    return {"id": item, "expires_at": until}


def project_deleted_groups(db, uid, pid, root, lifetime, checks):
    access, expire, now, readable = checks
    project = access(uid, pid, write=True)
    expire(pid)
    query = project_deleted_query(pid, uid, project["user_id"], now()-lifetime, root)
    return [group for group in project_trash_groups(db.execute(*query)) if project_trash_visible(uid, group, readable)]
