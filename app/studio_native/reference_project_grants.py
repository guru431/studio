"""Правила доступа к подключениям и проектам, отзыв выдач и пробуждение потоков."""


_OPEN = ("(NOT EXISTS (SELECT 1 FROM access_rules r WHERE r.kind = ? AND r.item_id = {item} AND r.tool = {tool})"
         " OR EXISTS (SELECT 1 FROM access_rules r JOIN access_rule_groups g ON g.rule_id = r.id"
         " JOIN access_group_members m ON m.group_id = g.group_id"
         " WHERE r.kind = ? AND r.item_id = {item} AND r.tool = {tool} AND m.user_id = ?))")


def access_query(uid, kind, item, tool):
    clause = _OPEN.format(item="?", tool="?")
    args = (kind, item, "", kind, item, "", uid)
    if tool is not None:
        return "SELECT " + clause + " AND " + clause, (*args, kind, item, tool, kind, item, tool, uid)
    return "SELECT " + clause, args


def access_predicate(uid, kind, column):
    return _OPEN.format(item=column, tool="''"), (kind, kind, uid)


def access_ids(ids, members):
    unique = sorted(set(ids))
    table = "users" if members else "access_groups"
    sql = f"SELECT count(*) FROM {table} WHERE id IN ({','.join('?' * len(unique))})" if unique else None
    return sql, unique


def access_rule_ids(rows):
    groups = [row[0] for row in rows]
    if groups:
        return [] if groups == [None] else groups


def grant_query(uid, aid, pid, live, now):
    sql = (" FROM project_members m JOIN agents a ON a.id = m.agent_id JOIN users u ON u.id = a.user_id"
           " WHERE m.user_id = ? AND m.agent_id = ?")
    suffix = " AND u.disabled = 0 AND " + live
    if pid is None:
        return "SELECT m.project" + sql + suffix, (uid, aid, now)
    return "SELECT m.role" + sql + " AND m.project = ?" + suffix, (uid, aid, pid, now)


def grant_visible(row, uid, aid, pid, shared, projects):
    return row is not None and (row["user_id"] == uid or row["platform"] != "android" and
                                (pid in projects(uid, aid) if pid is not None else shared and bool(projects(uid, aid))))


def grant_create(aid, pid, uid, now, body, terms):
    return ("INSERT INTO project_members(agent_id, project, user_id, created, role, expires)"
            " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (aid, pid, uid, now, body.role, None if body.term is None else now + terms[body.term]))


def grant_update(aid, pid, uid, role, current):
    return (role == "editor" and current[0] != "editor",
            ("UPDATE project_members SET role = ? WHERE agent_id = ? AND project = ? AND user_id = ?"
             " AND role = ? AND created = ? AND expires IS ?", (role, aid, pid, uid, *current)))


def revoke_grants(grants):
    result = []
    for aid, pid, uid in grants:
        for table in ("project_members", "code_member_tabs", "chat_shares"):
            result.append((f"DELETE FROM {table} WHERE agent_id = ? AND project = ? AND user_id = ?", (aid, pid, uid)))
        result.append(("UPDATE code_place SET agent_id = NULL, project = NULL WHERE user_id = ?"
                       " AND agent_id = ? AND project = ?", (uid, aid, pid)))
    return result


def revoke_previews(grants, pdfs, views, watchers):
    computers = set()
    for aid, pid, uid in grants:
        computers.add(aid)
        pdf = pdfs.get(uid)
        if pdf and pdf[0][:2] == (aid, pid):
            del pdfs[uid]
        view = views.get(uid)
        if view and view[2:4] == (aid, pid):
            del views[uid]
    return [q for (aid, _), queues in watchers.items() if aid in computers for q in queues if not q.full()]
