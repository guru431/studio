"""Чтение групп и правил для подключений и MCP."""
from .reference_project_grants import access_query, access_rule_ids
from .reference_user_settings import access_groups, access_tools


def access_forward(db, script):
    count = db.execute("SELECT count(*) FROM access_rollback").fetchone()[0]
    if count:
        db.executescript(script)
    return count


def access_admin(db, uid):
    row = db.execute("SELECT is_admin FROM users WHERE id = ?", (uid,)).fetchone()
    return row is not None and bool(row["is_admin"])


def access_open(db, uid, kind, item_id, tool):
    return bool(db.execute(*access_query(uid, kind, item_id, tool)).fetchone()[0])


def access_group_list(db):
    rows = db.execute(
        "SELECT g.id, g.name, g.system_key, m.user_id FROM access_groups g"
        " LEFT JOIN access_group_members m ON m.group_id=g.id ORDER BY g.name COLLATE NOCASE, g.id, m.user_id")
    return access_groups(rows)


def access_memberships(db, uid):
    return [r[0] for r in db.execute(
        "SELECT group_id FROM access_group_members WHERE user_id = ? ORDER BY group_id", (uid,))]


def access_system_member(db, uid, key):
    return db.execute("SELECT 1 FROM access_group_members m JOIN access_groups g ON g.id = m.group_id"
                            " WHERE m.user_id = ? AND g.system_key = ?", (uid, key)).fetchone() is not None


def access_group_rule(db, kind, item_id, tool):
    rows = db.execute("SELECT g.group_id FROM access_rules r LEFT JOIN access_rule_groups g ON g.rule_id = r.id"
                            " WHERE r.kind = ? AND r.item_id = ? AND r.tool = ? ORDER BY g.group_id", (kind, item_id, tool))
    return access_rule_ids(rows)


def access_server_rules(db, sid):
    rows = db.execute(
        "SELECT r.tool, g.group_id FROM access_rules r LEFT JOIN access_rule_groups g ON r.id=g.rule_id"
        " WHERE r.kind='mcp' AND r.item_id=? AND r.tool!='' ORDER BY r.tool, g.group_id", (sid,))
    return access_tools(rows)
