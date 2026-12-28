"""Чтение и изменение выдач проектов и область доступа запроса к мосту."""
from .reference_agent_exchange import agent_shared_args
from .reference_project_grants import grant_create, grant_query, grant_update, grant_visible, revoke_previews
from .reference_share_folders import project_members


def member_projects(db, uid, aid, live, now):
    return [r[0] for r in db.execute(*grant_query(uid, aid, None, live, now))]


def member_project_role(db, uid, aid, pid, live, now):
    if pid is None:
        return None
    row = db.execute(*grant_query(uid, aid, pid, live, now())).fetchone()
    return row[0] if row else None


def member_agent(db, uid, aid, pid, shared, projects):
    row = db.execute("SELECT id, user_id, name, has_pin, platform FROM agents WHERE id = ?", (aid,)).fetchone()
    if grant_visible(row, uid, aid, pid, shared, projects):
        return row


def member_listing(db, aid, pid, live, now):
    rows = db.execute(
        "SELECT u.id, u.login, u.disabled, m.role, m.expires FROM project_members m JOIN users u ON u.id = m.user_id"
        " WHERE m.agent_id = ? AND m.project = ? AND " + live + " ORDER BY u.login", (aid, pid, now))
    return project_members(rows)


def owner_grants(db, owner):
    return [tuple(r) for r in db.execute(
        "SELECT m.agent_id, m.project, m.user_id FROM project_members m JOIN agents a ON a.id = m.agent_id"
        " WHERE a.user_id = ?", (owner,))]


def member_assign(db, owner, aid, pid, body, terms, hooks):
    now, expire = hooks
    identity = body.login.strip().lower()
    row = db.execute("SELECT id FROM users WHERE (login = ? OR email = ?) AND disabled = 0",
                     (identity, identity)).fetchone()
    if row is None or row["id"] == owner:
        return None
    stamp = now()
    expire()
    created = db.execute(*grant_create(aid, pid, row["id"], stamp, body, terms)).rowcount
    return row["id"], bool(created)


def member_role_change(db, aid, pid, uid, role):
    current = db.execute(
        "SELECT role, created, expires FROM project_members WHERE agent_id = ? AND project = ? AND user_id = ?",
        (aid, pid, uid)).fetchone()
    if current is None:
        return None
    return grant_update(aid, pid, uid, role, current)


def member_notify_revoked(grants, pdfs, views, watchers):
    for queue in revoke_previews(grants, pdfs, views, watchers):
        queue.put_nowait(("ping", None))


def member_request_scope(args, agent, uid, pid, op, access):
    if agent["user_id"] == uid:
        return None
    aid = agent["id"]
    scope = access.projects(uid, aid)
    viewer = access.role(uid, aid, pid) == "viewer"
    agent_shared_args(args, scope, pid, op, viewer, access.READ_OPS)
    return scope
