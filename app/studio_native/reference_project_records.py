"""Изменения совместных проектов, вкладок, отметок чата и привязки компьютера."""
from .reference_account_changes import agent_replacement_writes
from .reference_agent_feed import activity_grants
from .reference_bridge_lifecycle import bridge_unread
from .reference_project_grants import revoke_grants
from .reference_project_state import workspace_stale
from .reference_tab_state import workspace_doc
from .reference_workspace_actions import agent_chat_listing, workspace_drop, workspace_read, workspace_writes


def workspace_load(db, uid, allowed):
    place = db.execute("SELECT panel_id, agent_id, project, view, pinned_projects FROM code_place WHERE user_id = ?",
                       (uid,)).fetchone()
    rows = db.execute(
        "SELECT agent_id, project, tabs, active, touched, rowid AS position FROM code_tabs WHERE user_id = ?"
        " UNION ALL SELECT agent_id, project, tabs, active, touched, rowid FROM code_member_tabs"
        " WHERE user_id = ? ORDER BY touched DESC, position DESC", (uid, uid))
    return workspace_doc(place, rows, allowed)


def workspace_change(db, uid, body, member, now, tabs, projects):
    read = workspace_read(uid, body, member)
    row = db.execute(*read).fetchone() if read else None
    writes, prune = workspace_writes(uid, body, member, row, now, tabs, projects)
    for query in writes:
        db.execute(*query)
    if prune:
        for query in workspace_stale(db.execute(*prune), uid):
            db.execute(*query)


def workspace_forget_chat(db, aid, pid, chat):
    rows = db.execute("SELECT user_id, tabs, active, 0 AS member FROM code_tabs WHERE agent_id=?1 AND project=?2"
                      " UNION ALL SELECT user_id, tabs, active, 1 FROM code_member_tabs WHERE agent_id=?1 AND project=?2",
                      (aid, pid))
    for query in workspace_drop(aid, pid, chat, rows):
        db.execute(*query)


def agent_chat_index(db, uid, aid, pid, data, include_studio, access):
    rows = db.execute(
        "SELECT project, session_id, state, created, updated, engine, origin, new_draft FROM code_chats"
        " WHERE agent_id = ? AND user_id = ? AND project = ?", (aid, uid, pid))
    result, update = agent_chat_listing(data, rows, (aid, pid), include_studio, access)
    if update:
        db.execute(*update)
    return result


def agent_forget_chat(db, uid, aid, pid, chat, drop, forget):
    db.execute("DELETE FROM code_chats WHERE user_id = ? AND agent_id = ? AND project = ? AND session_id = ?",
               (uid, aid, pid, chat))
    db.execute("DELETE FROM chat_shares WHERE agent_id = ? AND project = ? AND session_id = ?", (aid, pid, chat))
    drop(aid, pid, chat)
    forget(aid, chat)


def project_drop_grants(db, grants):
    for query in revoke_grants(grants):
        db.execute(*query)


def project_expire_grants(db, now):
    grants = [tuple(row) for row in db.execute(
        "SELECT agent_id, project, user_id FROM project_members WHERE expires <= ?", (now,))]
    project_drop_grants(db, grants)
    return grants


def project_revoke_grant(db, aid, pid, uid):
    row = db.execute("SELECT 1 FROM project_members WHERE agent_id = ? AND project = ? AND user_id = ?",
                     (aid, pid, uid)).fetchone()
    project_drop_grants(db, [(aid, pid, uid)])
    return row is not None


def project_leave_grants(db, aid, uid):
    row = db.execute("SELECT id, user_id, name FROM agents WHERE id = ? AND user_id != ?", (aid, uid)).fetchone()
    grants = [] if row is None else [(aid, r[0], uid) for r in db.execute(
        "SELECT project FROM project_members WHERE agent_id = ? AND user_id = ?", (aid, uid))]
    project_drop_grants(db, grants)
    return row, grants


def project_revoked_agents(db, uid, grants):
    computers = {r["id"]: r for r in db.execute("SELECT id, name FROM agents WHERE user_id = ?", (uid,))}
    return [computers[aid] for aid, _, _ in grants]


def project_present(found, pid):
    return any(i.get("pid") == pid for i in found.get("items", []) if isinstance(i, dict))


def agent_mark_read(db, aid, pid, uid, marks):
    for chat, revision in marks:
        db.execute("INSERT INTO code_attention_seen(agent_id, chat, user_id, revision)"
                   " SELECT agent_id, chat, ?, revision FROM code_attention WHERE agent_id = ? AND project = ?"
                   " AND chat = ? AND revision = ? ON CONFLICT(agent_id, chat, user_id)"
                   " DO UPDATE SET revision = excluded.revision", (uid, aid, pid, chat, revision))
        db.execute("UPDATE code_attention SET seen = 1 WHERE agent_id = ? AND project = ? AND chat = ?"
                   " AND revision = ?", (aid, pid, chat, revision))


def agent_unread(db, aid, uid, since):
    rows = db.execute(
        "SELECT c.project, c.chat, c.revision, c.finished FROM code_attention c LEFT JOIN code_attention_seen s"
        " ON s.agent_id = c.agent_id AND s.chat = c.chat AND s.user_id = ? AND s.revision = c.revision"
        " WHERE c.agent_id = ? AND s.user_id IS NULL ORDER BY c.finished DESC", (uid, aid)).fetchall()
    return bridge_unread(rows, since)


def agent_activity_scope(db, aid, uid, allowed, studio):
    since = None if allowed is None else activity_grants(db.execute(
        "SELECT project, created FROM project_members WHERE agent_id = ? AND user_id = ?",
        (aid, uid)).fetchall(), allowed)
    hidden = set() if studio else {r[0] for r in db.execute(
        "SELECT session_id FROM code_chats WHERE agent_id=? AND engine='studio'", (aid,))}
    return agent_unread(db, aid, uid, since), hidden


def agent_inventory(db, uid, details):
    columns = ("id, user_id, name, has_pin, cc_version, projects_root, created, last_seen, platform"
               if details else "id, name, user_id, has_pin")
    order = "created, id" if details else "id"
    return db.execute(f"SELECT {columns} FROM agents WHERE user_id = ? OR id IN"
                      " (SELECT m.agent_id FROM project_members m JOIN agents a ON a.id = m.agent_id"
                      f" JOIN users u ON u.id = a.user_id WHERE m.user_id = ? AND u.disabled = 0) ORDER BY {order}",
                      (uid, uid)).fetchall()


def agent_replace_device(db, uid, aid, new_id, replace):
    if new_id == aid:
        raise ValueError(422, "same", "выберите новый компьютер")
    rows = [db.execute("SELECT id, name, key_hash, has_pin, projects_root, cc_version, last_seen, platform FROM agents"
                       " WHERE id = ? AND user_id = ?", (i, uid)).fetchone() for i in (aid, new_id)]
    if None in rows:
        raise ValueError(404, "not_found", "нет такого компьютера")
    if any(row["platform"] == "android" for row in rows):
        raise ValueError(409, "unsupported", "Привязку телефона нельзя переносить")
    if replace:
        for query in agent_replacement_writes(aid, rows[1]):
            db.execute(*query)
    return rows
