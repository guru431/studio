"""Проверка маршрута рабочего места, выдача результата и отметки чатов."""
import re

from .reference_bridge_access import bridge_session_user
from .reference_bridge_requests import agent_request_args
from .reference_events import chat_id
from .reference_project_membership import member_request_scope
from .reference_workspace_actions import agent_chat_insert, agent_chat_state


def workspace_project(request, aid, pid, chat, edit, capability, checks):
    lookup, editable, require, refuse = checks
    agent = lookup(request, aid)
    if not re.fullmatch(r"[0-9a-f]{16}", pid):
        raise refuse(422, "project", "неверный проект")
    if chat is not None and not chat_id(chat):
        raise refuse(422, "chat", "неверный чат")
    if edit:
        editable(request, aid, pid)
    if capability is not None:
        require(aid, capability)
    return agent


def workspace_response_ready(request, aid, checks):
    lookup, session, refuse = checks
    lookup(request, aid)
    if not session(request.state.digest):
        raise refuse(409, "closed", "Сеанс Студии закрыт")


def workspace_request_scope(request, aid, op, args, passive, access, checks):
    engine, require, refuse, invalid = checks
    passive = passive or request.headers.get("x-studio-passive") == "1"
    pid = args.get("project") or request.path_params.get("pid")
    agent = access.agent(request.state.user.id, aid, pid, shared=op in ("projects", "activity"))
    try:
        scope = member_request_scope(args, agent, request.state.user.id, pid, op, access)
    except ValueError as exc:
        if str(exc) == "project":
            raise refuse(404, "not_found", "нет такого компьютера", computer=True) from None
        if str(exc) == "viewer":
            raise refuse(403, "readonly", access.READONLY) from None
        raise
    if issue := agent_request_args(args, request, aid, engine, require, invalid):
        raise refuse(422, "invalid", issue)
    return passive, pid, agent, scope


def workspace_delivery(request, aid, pid, shared, while_locked, success, checks):
    session, access, require, refuse, links = checks
    if not session(request.state.digest, while_locked):
        raise refuse(409, "closed", "Сеанс Студии закрыт")
    if success:
        agent, link, args = success
        if agent["platform"] == "android":
            access.owner(request, aid)
            if links.get(aid) is not link:
                raise refuse(409, "offline", "Телефон переподключился")
    if shared:
        access.agent(request.state.user.id, aid, pid, shared=pid is None)
    if success and args.get("engine") == "studio":
        require(request.state.user.id, agent["user_id"])


def workspace_stream_user(db, digest, access, studio, clock, checks):
    locked, agent, available = checks
    uid = bridge_session_user(db, digest, clock, False, locked)
    if uid is None:
        return False
    owner = agent(uid, *access)["user_id"] if access is not None else uid
    return not studio or available(uid, owner)


def workspace_grants_expired(db, now):
    return not db.in_transaction and db.execute(
        "SELECT 1 FROM project_members WHERE expires <= ? LIMIT 1", (now(),)).fetchone() is not None


def workspace_change_role(db, update):
    return bool(db.execute(*update).rowcount)


def workspace_completed(db, aid, pid, chat, finished, token, now):
    revision = token(16)
    db.execute(
        "INSERT INTO code_attention(agent_id, project, chat, revision, finished, seen) VALUES (?, ?, ?, ?, ?, 0)"
        " ON CONFLICT(agent_id, chat) DO UPDATE SET project = excluded.project, revision = excluded.revision,"
        " finished = excluded.finished, seen = 0",
        (aid, pid, chat, revision, now() if finished is None else finished))
    return revision


def workspace_clear_attention(db, aid, chat):
    db.execute("DELETE FROM code_attention WHERE agent_id = ? AND chat = ?", (aid, chat))


def workspace_revision(db, aid, pid, chat):
    row = db.execute("SELECT revision FROM code_attention WHERE agent_id = ? AND project = ? AND chat = ?",
                     (aid, pid, chat)).fetchone()
    return row["revision"] if row is not None else None


def workspace_chat_known(db, uid, aid, pid, chat, studio):
    row = db.execute("SELECT origin FROM code_chats WHERE user_id = ? AND agent_id = ? AND project = ?"
                     " AND session_id = ?", (uid, aid, pid, chat)).fetchone()
    return row is not None and (not studio or row["origin"] == "studio")


def workspace_chat_update(db, scope, state, engine, now, create):
    return bool(db.execute(*agent_chat_state(scope, state, engine, now, create)).rowcount)


def workspace_fork_chat(db, scope, data, now, actor, check, refuse):
    uid, aid, pid, chat, engine = scope
    child = data.get("chat")
    if not isinstance(child, str) or child == chat:
        raise refuse(502, "bridge", "Мост не создал независимый чат")
    if not chat_id(child):
        raise refuse(422, "chat", "неверный чат")
    check(actor)
    check(uid)
    db.execute(*agent_chat_insert(uid, aid, pid, child, now, engine, False))
    return child


def workspace_edit_prompt(db, request, aid, pid, chat, access, checks):
    now, engine, capability, refuse = checks
    access.owner(request, aid)
    if db.execute("SELECT 1 FROM project_members m WHERE agent_id = ? AND project = ? AND "
                  + access.LIVE + " LIMIT 1", (aid, pid, now())).fetchone():
        raise refuse(409, "unsupported", "Изменение истории доступно в личных проектах")
    if engine(request, aid, chat) != "codex":
        raise refuse(409, "unsupported", "Этот помощник не поддерживает замену отправленного сообщения")
    capability(aid, "codex_prompt_revert")


def workspace_turn_engine(request, scope, op, body, link, checks):
    aid, pid, chat = scope
    engine, capability, editable, require, refuse = checks
    if op == "steer" and link is not None and not link.hello.get("chat_control"):
        raise refuse(409, "unsupported", "Обновите мост для отправки уточнений во время работы")
    if op == "steer" and body.mode == "queue":
        capability(aid, "queue_edit")
    selected = engine(request, aid, chat)
    if body.replace_message_id is not None:
        if op != "turn":
            raise refuse(422, "invalid", "Во время хода заменять сообщения нельзя")
        editable(request, aid, pid, chat)
    if selected != "claude":
        require(aid, selected)
    return selected
