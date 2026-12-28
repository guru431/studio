"""Действия рабочего места, записи сессий помощников и завершение Studio CLI."""
import json

from .reference_project_state import workspace_tabs, workspace_pin_data
from .reference_sessions import agent_chats


def workspace_read(uid, body, member):
    if body.op == "pin":
        return "SELECT pinned_projects FROM code_place WHERE user_id = ?", (uid,)
    if body.op in ("open", "close", "move"):
        table = "code_member_tabs" if member else "code_tabs"
        return (f"SELECT tabs, active FROM {table} WHERE user_id = ? AND agent_id = ? AND project = ?",
                (uid, body.aid, body.pid))


def workspace_writes(uid, body, member, row, now, tabs, projects):
    aid, pid, op = body.aid, body.pid, body.op
    table = "code_member_tabs" if member else "code_tabs"
    writes = []
    prune = None
    if op in ("open", "close", "move"):
        change = workspace_tabs(table, (uid, aid, pid), row, op, body.chat, tabs if op == "open" else body.index or 0, now)
        if change:
            writes.append(change)
    if op == "open":
        prune = ("SELECT 0 AS member, rowid AS pos, touched FROM code_tabs WHERE user_id = ?"
                 " UNION ALL SELECT 1, rowid, touched FROM code_member_tabs WHERE user_id = ?"
                 " ORDER BY touched DESC, pos DESC LIMIT -1 OFFSET ?", (uid, uid, projects))
    if op in ("open", "place"):
        writes.append(("INSERT INTO code_place(user_id, agent_id, project, view) VALUES (?, ?, ?, ?)"
                       " ON CONFLICT(user_id) DO UPDATE SET agent_id = excluded.agent_id, project = excluded.project,"
                       " view = excluded.view", (uid, aid, pid, "chat" if op == "open" else body.view)))
        writes.append((f"UPDATE {table} SET touched = ? WHERE user_id = ? AND agent_id = ? AND project = ?",
                       (now, uid, aid, pid)))
    elif op == "pin":
        pins = workspace_pin_data(row, aid, pid, body.pinned, projects)
        writes.append(("INSERT INTO code_place(user_id, pinned_projects) VALUES (?, ?)"
                       " ON CONFLICT(user_id) DO UPDATE SET pinned_projects = excluded.pinned_projects", (uid, pins)))
    elif op == "panel":
        writes.append(("INSERT INTO code_place(user_id, panel_id) VALUES (?, ?)"
                       " ON CONFLICT(user_id) DO UPDATE SET panel_id = excluded.panel_id", (uid, aid)))
    return writes, prune


def workspace_drop(aid, pid, chat, rows):
    changes = []
    for row in rows:
        table = "code_member_tabs" if row["member"] else "code_tabs"
        change = workspace_tabs(table, (row["user_id"], aid, pid), row, "close", chat, 0, None)
        if change:
            changes.append(change)
    return changes


def agent_chat_listing(data, rows, scope, studio, access):
    aid, pid = scope
    marks = {r["session_id"]: r for r in rows}
    result, drafts = agent_chats(data, marks, pid, studio, access)
    query = None
    if drafts:
        query = ("UPDATE code_chats SET new_draft = 0 WHERE agent_id = ? AND project = ?"
                 " AND session_id IN (SELECT value FROM json_each(?))", (aid, pid, json.dumps(drafts)))
    return result, query


def agent_chat_insert(uid, aid, pid, cid, now, engine, draft):
    return ("INSERT INTO code_chats(user_id, agent_id, project, session_id, state, created, updated, engine,"
            " origin, new_draft) VALUES (?, ?, ?, ?, 'open', ?, ?, ?, 'studio', ?)",
            (uid, aid, pid, cid, now, now, engine, int(draft)))


def agent_chat_state(scope, state, engine, now, create):
    uid, aid, pid, cid = scope
    if create:
        return ("INSERT INTO code_chats(user_id, agent_id, project, session_id, state, created, updated, engine)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(agent_id, session_id)"
                " DO UPDATE SET state=excluded.state, updated=excluded.updated WHERE project=excluded.project",
                (uid, aid, pid, cid, state, now, now, engine))
    return ("UPDATE code_chats SET state = ?, updated = ? WHERE user_id = ? AND agent_id = ?"
            " AND session_id = ? AND project = ?", (state, now, uid, aid, cid, pid))


def cli_turn_open(uid, aid, args, turn, now):
    args["studio_turn"] = turn
    return [("DELETE FROM studio_cli_turns WHERE created<?", (now - 86400,)),
            ("INSERT INTO studio_cli_turns(agent_id,turn,user_id,project,chat,created) VALUES(?,?,?,?,?,?)",
             (aid, turn, uid, args["project"], args["chat"], now))]


def cli_turn_end(aid, turn, completed, now):
    if not isinstance(turn, str) or len(turn) != 32:
        return []
    if not completed:
        return [("DELETE FROM studio_cli_turns WHERE agent_id=? AND turn=?", (aid, turn))]
    stamp = now()
    return [("INSERT INTO code_chats(user_id,agent_id,project,session_id,state,created,updated,engine) "
            "SELECT a.user_id,t.agent_id,t.project,t.chat,'open',?,?,'studio' FROM studio_cli_turns t "
            "JOIN agents a ON a.id=t.agent_id WHERE t.agent_id=? AND t.turn=? AND t.project=? AND t.chat=? "
            "ON CONFLICT(agent_id,session_id) DO NOTHING", (stamp, stamp, aid, turn, *completed)),
            ("DELETE FROM studio_cli_turns WHERE agent_id=? AND turn=? AND project=? AND chat=?", (aid, turn, *completed))]
