"""Вкладки рабочего места и сверка копий, выбранных сервером."""
import json

from .reference_agent_json import mirror_digest
from .reference_mirror_plan import mirror_result, mirror_revised
from .reference_mirror_view import copy_repositories
from .reference_mirrors import mirror_plan
from .reference_tab_state import tab_open, tab_close, tab_move, workspace_pins


def workspace_tabs(table, scope, row, op, chat, index, now):
    if table not in ("code_tabs", "code_member_tabs"):
        raise ValueError("table")
    tabs, active = (json.loads(row["tabs"]), row["active"]) if row else ([], None)
    if op == "open":
        tab_open(tabs, chat, index)
        return (f"INSERT INTO {table}(user_id, agent_id, project, tabs, active, touched) VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT DO UPDATE SET tabs = excluded.tabs, active = excluded.active, touched = excluded.touched",
                (*scope, json.dumps(tabs), chat, now))
    where = " WHERE user_id = ? AND agent_id = ? AND project = ?"
    if op == "move":
        if tab_move(tabs, chat, index):
            return f"UPDATE {table} SET tabs = ?{where}", (json.dumps(tabs), *scope)
    elif op == "close":
        changed, active = tab_close(tabs, chat, active)
        if changed:
            if not tabs:
                return f"DELETE FROM {table}{where}", scope
            return f"UPDATE {table} SET tabs = ?, active = ?{where}", (json.dumps(tabs), active, *scope)
    else:
        raise ValueError("op")


def workspace_pin_data(row, aid, pid, pinned, limit):
    return json.dumps(workspace_pins(json.loads(row[0]) if row else [], aid, pid, pinned, limit))


def workspace_stale(rows, uid):
    return [(f"DELETE FROM {'code_member_tabs' if member else 'code_tabs'} WHERE user_id = ? AND rowid = ?", (uid, pos))
            for member, pos, _ in rows]


def mirror_candidates(copies, own, agents):
    grouped = {row["agent"] for row in copies if row["grp"] == own}
    return [agent for agent in agents if agent["id"] not in grouped]


def mirror_source_info(source):
    name, repositories = source.get("name"), source.get("repositories")
    if not isinstance(name, str) or not 1 <= len(name) <= 120 or not copy_repositories(repositories):
        raise ValueError("project")
    return name, repositories


def mirror_policy(exclude, patterns, limit):
    if len(patterns) > limit:
        raise ValueError("после объединения слишком много шаблонов исключений")
    return ({"exclude": exclude} if exclude else {}) | ({"patterns": patterns} if patterns else {})


def mirror_member(members, aid):
    return next((row for row in members if row["agent"] == aid), None)


def mirror_compare(scope, entries, current, pair, windows, held, history):
    revisions, known, reasons = history
    planned = mirror_plan(entries, current or {}, pair.state_y or {}, windows, held or {},
                          mirror_revised(current, revisions, known))
    updates, remove = planned[:2]
    marker = pair.mark if pair.state_y is not None and (updates or remove) else None
    token = mirror_digest([*scope, pair.synced, marker, entries, current, revisions])
    return mirror_result(token, current, scope[-1], planned, reasons), updates, remove


def mirror_pair_ok(mine, other):
    return mine is not None and other is not None and other["grp"] == mine["grp"] and other["id"] != mine["id"]


def mirror_settings(cid, auto, review):
    result = {"id": cid, "auto": auto}
    return result if review is None else result | {"review": review}
