"""Публичные поля панели администратора. Права и ввод-вывод остаются в обработчиках."""
import json
import re


def admin_user(row):
    groups = json.loads(row["access_groups"])
    return {"id": row["id"], "login": row["login"], "name": row["name"], "is_admin": bool(row["is_admin"]),
            "email": row["email"],
            "disabled": bool(row["disabled"]), "created": row["created"], "connections": row["connections"],
            "ldap": row["ldap_guid"] is not None,
            "groups": [gid for gid, _ in groups], "group_names": [name for _, name in groups]}


def admin_users(rows, busy, present, now, recent_sec, oidc):
    items = []
    for row in rows:
        uid, last = row["id"], row["last_activity"]
        online = not row["disabled"] and uid in present
        recent = not row["disabled"] and last is not None and now - last < recent_sec
        status = "working" if not row["disabled"] and uid in busy else "recent" if recent else "inactive"
        item = {**admin_user(row), "activity": status, "last_activity": last, "online": online,
                "recently_active": recent}
        if oidc:
            item["cleaner_oidc_subject"] = row["cleaner_oidc_subject"]
        items.append(item)
    return items


def admin_patch(login, name, is_admin, disabled, pattern):
    changes = {}
    if login is not None:
        login = login.strip().lower()
        if not re.fullmatch(pattern, login):
            raise ValueError("login")
        changes["login"] = login
    if name is not None:
        if not name.strip():
            raise ValueError("name")
        changes["name"] = name.strip()
    if is_admin is not None:
        changes["is_admin"] = int(is_admin)
    if disabled is not None:
        changes["disabled"] = int(disabled)
    return changes


def admin_storage(waiting, orphans, last, copy, stale_sec, now):
    files, since = waiting
    check = None if last is None else {k: last[k] for k in ("ok", "problems", "at", "backup_at")} | {
        "skipped": bool(last.get("skipped")), "age": now - last["at"]}
    return {"pending": {"files": files, "since": since}, "orphans": orphans, "check": check,
            "copy": {"ok": copy["ok"], "at": copy["at"]} if copy else None, "stale_sec": stale_sec}


def admin_share(state, probe, now):
    backup = {"state": "unknown"}
    if state == "ok":
        free, total, copies, newest = probe
        share = {"state": "ok", "free": free, "total": total}
        if copies:
            backup = {"state": "ok", "copies": copies, "at": newest, "age": now - newest}
        elif copies == 0:
            backup = {"state": "none"}
    else:
        share = {"state": state, "message": "хранилище не отвечает" if state == "stalled" else "хранилище недоступно"}
    return {"share": share, "backup": backup}


def admin_allowlist(parsed, supplied):
    entries, comments = [], {}
    for text, entry in parsed:
        if entry not in entries:
            entries.append(entry)
            comment = supplied.get(entry, supplied.get(text, ""))
            if comment:
                comments[entry] = comment
    return {"entries": entries, "comments": comments}


def admin_policy(rules):
    return {"tools": {tool: {"open_world": None if r["open_world"] is None else bool(r["open_world"]),
                             "confirm": None if r["confirm"] is None else "never" if r["confirm"] == "never"
                             else "always"}
                      for tool, r in sorted(rules.items())}}


def admin_policy_rows(sid, rules):
    return [(sid, tool, None if rule.open_world is None else int(rule.open_world),
             {"never": "never", "always": "true"}.get(rule.confirm))
            for tool, rule in rules.items() if rule.open_world is not None or rule.confirm is not None]
