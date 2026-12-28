"""Изменение групп и правил общего доступа в транзакции вызывающей стороны."""
from .reference_project_grants import access_ids


def _group(db, gid, bad):
    row = db.execute("SELECT name, system_key FROM access_groups WHERE id = ?", (gid,)).fetchone()
    if row is None:
        raise bad("gone", "такой группы нет", 404)
    return row


def access_save_group(db, gid, name, now, bad):
    if gid is not None and _group(db, gid, bad)["system_key"] is not None:
        raise bad("group", "Название встроенной группы изменить нельзя", 409)
    key = name.casefold()
    if db.execute("SELECT 1 FROM access_groups WHERE name_key = ? AND id IS NOT ?", (key, gid)).fetchone():
        raise bad("taken", "группа с таким именем уже есть", 409)
    if gid is None:
        gid = db.execute("INSERT INTO access_groups(name, name_key, created) VALUES (?, ?, ?)",
                         (name, key, now())).lastrowid
        members = []
    else:
        db.execute("UPDATE access_groups SET name = ?, name_key = ? WHERE id = ?", (name, key, gid))
        members = [r[0] for r in db.execute(
            "SELECT user_id FROM access_group_members WHERE group_id = ? ORDER BY user_id", (gid,))]
    return {"id": gid, "name": name, "members": members}


def access_delete_group(db, gid, bad):
    if _group(db, gid, bad)["system_key"] is not None:
        raise bad("group", "Встроенную группу удалить нельзя", 409)
    if db.execute("SELECT 1 FROM kb_rules r WHERE r.group_id = ? AND NOT EXISTS"
                  " (SELECT 1 FROM kb_rules other WHERE other.kb_id = r.kb_id AND other.group_id <> ?) LIMIT 1",
                  (gid, gid)).fetchone():
        raise bad("group", "Сначала измените доступ к базе знаний, ограниченной только этой группой", 409)
    db.execute("DELETE FROM access_groups WHERE id = ?", (gid,))


def _checked(db, ids, members, bad):
    sql, wanted = access_ids(ids, members)
    if sql and db.execute(sql, wanted).fetchone()[0] != len(wanted):
        if members:
            raise bad("user", "такой учётки нет", 422)
        raise bad("group", "такой группы нет", 422)
    return wanted


def access_set_members(db, gid, ids, bad):
    group = _group(db, gid, bad)
    wanted = _checked(db, ids, True, bad)
    db.execute("DELETE FROM access_group_members WHERE group_id = ?", (gid,))
    db.executemany("INSERT INTO access_group_members(group_id, user_id) VALUES (?, ?)",
                   [(gid, uid) for uid in wanted])
    return {"id": gid, "name": group["name"], "members": wanted}


def _shared(db, table, item, bad):
    if db.execute(f"SELECT 1 FROM {table} WHERE id = ? AND user_id IS NULL", (item,)).fetchone() is None:
        raise bad("gone", "такого общего подключения нет", 404)


def _write(db, kind, item, tool, groups):
    args = (kind, item, tool)
    db.execute("DELETE FROM access_rules WHERE kind = ? AND item_id = ? AND tool = ?", args)
    if groups is not None:
        rid = db.execute("INSERT INTO access_rules(kind, item_id, tool) VALUES (?, ?, ?)", args).lastrowid
        db.executemany("INSERT INTO access_rule_groups(rule_id, group_id) VALUES (?, ?)",
                       [(rid, gid) for gid in groups])


def access_set_rule(db, kind, item, tool, groups, bad):
    _shared(db, {"mcp": "mcp_servers", "connection": "connections"}[kind], item, bad)
    clean = None if groups is None else _checked(db, groups, False, bad)
    _write(db, kind, item, tool, clean)
    return len(clean) if clean is not None else None


def access_set_tools(db, sid, rules, bad):
    _shared(db, "mcp_servers", sid, bad)
    clean = {tool: _checked(db, groups, False, bad) for tool, groups in rules.items()}
    db.execute("DELETE FROM access_rules WHERE kind = 'mcp' AND item_id = ? AND tool != ''", (sid,))
    for tool, groups in clean.items():
        _write(db, "mcp", sid, tool, groups)
