"""Поиск устройства, параметры запроса, чтение права сессии и начало потока."""
from .reference_agent_dispatch import bridge_engine, bridge_options
from .reference_agent_feed import device_events
from .reference_bridge_requests import agent_request_start, agent_session_valid
from .reference_device_catalog import device_event_filter
from .reference_event_feed import bridge_sse, without_overlay
from .reference_record_access import event_page


def bridge_device(db, header, action, digest):
    if not header.startswith("Bearer ") or len(header) <= 7:
        return None
    if action == "active":
        if len(header[7:]) > 256:
            return None
        sql = ("SELECT a.id, a.user_id, a.platform, a.key_hash FROM agents a JOIN users u ON u.id = a.user_id"
               " WHERE a.key_hash = ? AND NOT u.disabled")
    elif action == "link":
        sql = "SELECT a.id, a.user_id, a.name, a.key_hash FROM agents a WHERE a.key_hash = ?"
    elif action == "remove":
        sql = "DELETE FROM agents WHERE key_hash = ? RETURNING id, user_id, name"
    else:
        raise ValueError("device")
    return db.execute(sql, (digest(header[7:]),)).fetchone()


def bridge_event_history(db, uid, before, kinds, maximum, page):
    where = device_event_filter(before, kinds, maximum)
    rows = db.execute(*event_page(uid, page, None, where)).fetchall()
    return device_events(rows, page)


def bridge_request_read(db, link, args, identity, op, options, controls):
    uid, owner, aid = identity
    shared, passive, default = options
    require, configure, available, refuse = controls
    if shared and not link.hello.get("project_sharing"):
        raise refuse(409, "unsupported", "владелец должен обновить мост на компьютере до 0.19.0 для совместной работы")
    timeout = db.execute("SELECT computer_pin_timeout FROM users WHERE id = ?", (uid,)).fetchone()[0]
    try:
        reads = bridge_options(args, link.hello, op, passive, uid, timeout, default)
    except ValueError as exc:
        raise refuse(409, "unsupported", str(exc)) from None
    if args.get("engine") == "studio":
        require(uid, owner)
        if op in ("state", "turn"):
            configure(uid, aid, op, args, android=link.hello.get("android_v1", False))
    if not agent_request_start(link, args, reads, uid, owner, available):
        raise refuse(429, "busy", "Дождитесь завершения чтения настроек")
    return reads


def bridge_chat_engine(db, selected, project, agent, chat):
    row = db.execute("SELECT engine, project FROM code_chats WHERE user_id = ? AND agent_id = ? AND session_id = ?",
                     (agent["user_id"], agent["id"], chat)).fetchone() if chat is not None else None
    return bridge_engine(selected, project, row, chat is not None, agent["platform"] == "android")


def bridge_session_user(db, digest, now, while_locked, locked):
    row = db.execute("SELECT u.disabled, s.expires, s.user_id FROM sessions s"
                     " JOIN users u ON u.id = s.user_id WHERE s.digest = ?", (digest,)).fetchone()
    return row["user_id"] if agent_session_valid(row, now(), while_locked, locked, digest) else None


def bridge_first_event(first, digest, access, studio, check):
    if (studio or access is not None or first and first[0] == "unsent") and not check(digest, access, studio=studio):
        return bridge_sse("closed", {}), True
    if first is None:
        return None, False
    kind, data = first
    return bridge_sse(kind, without_overlay(data) if access is not None else data), False


def bridge_idle_events(unsent, digest, access, studio, check):
    if (studio or unsent) and not check(digest, access, studio=studio):
        return [bridge_sse("closed", {})]
    result = []
    if unsent:
        result.append(bridge_sse("unsent", {"unsent": unsent}))
    result.append(bridge_sse("idle", {}))
    return result


def bridge_request_log(request, agent, kind, member, device, ip, record):
    uid = request.state.user.id
    record(uid, agent["id"], agent["name"], kind, device=device(request), ip=ip(request))
    if kind == "session_start" and agent["user_id"] != uid:
        record(agent["user_id"], agent["id"], agent["name"], kind, device=member)


def bridge_metadata_request(link, pid):
    arguments = {"project": pid} if pid else {}
    return ("activity" if link and link.hello.get("project_activity") else "projects"), arguments
