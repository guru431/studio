"""Подготовка просьб проекта и состояний чата до и после ответа моста."""
from .reference_agent_turns import chat_quota, recovered_ids
from .reference_project_files import unsent_messages
from .reference_turn_input import turn_attachments, turn_images
from .reference_turn_wire import turn_directories, turn_settings
from .reference_workspace import agent_projects
from .reference_workspace_actions import agent_chat_insert


def agent_project_rows(db, items, agent, uid, live, now, options):
    project_counts, maximum = options
    aid = agent["id"]
    owner = agent["user_id"] == uid
    mirrors = project_counts(aid) if owner else {}
    shared = dict(db.execute("SELECT project, count(*) FROM project_members m WHERE agent_id = ? AND "
                             + live + " GROUP BY project", (aid, now())))
    grants = {} if owner else {r["project"]: r for r in db.execute(
        "SELECT project, role, expires FROM project_members m WHERE agent_id = ? AND user_id = ? AND "
        + live, (aid, uid, now()))}
    return agent_projects(items, owner, agent["platform"] == "android", mirrors, shared, grants, maximum)


def agent_summary_options(query):
    options = {name: query.get(name) == "true" for name in ("code_size", "refresh", "remote")}
    return options, query.get("last_message") == "true"


def agent_install_state(link, data):
    if data.get("state") not in ("installing", "ready"):
        raise ValueError("state")
    if link and not link.hello.get("studio"):
        link.hello["studio_install"] = data["state"]
    return {"state": data["state"]}


def agent_usage_view(raw, validate, engine, ignored, links):
    value = validate(raw)
    if value.engine != engine:
        raise ValueError("engine")
    return {**({"model_ignored": True} if ignored else {}),
            **value.model_dump(mode="json", exclude_unset=True,
                               exclude={"claude_resets"} if engine != "claude" else None), "links": links[engine]}


def agent_search_devices(db, uid):
    return [dict(row) for row in db.execute("SELECT id, name, user_id, has_pin FROM agents WHERE user_id = ?"
                                            " ORDER BY created, id", (uid,))]


def agent_create_chat(db, scope, recent, now, maximum):
    if not chat_quota(recent, now, maximum):
        return False
    uid, aid, pid, chat, engine = scope
    db.execute(*agent_chat_insert(uid, aid, pid, chat, now, engine, True))
    recent.append(now)
    return True


def agent_turn_files(images, items, limit, maximum):
    verified = turn_images([i.model_dump() for i in images], limit, maximum)
    files = turn_attachments([i.model_dump() for i in items], verified, limit, maximum)
    return verified, files


def agent_extra_settings(link, aid, engine, body, feature, capability):
    extra, required = turn_settings(bool(link and link.hello.get("android_v1")), engine, body)
    if required == "directories":
        feature(aid, engine, required)
    elif required:
        capability(aid, required)
    if extra.get("additional_directories") and not turn_directories(extra["additional_directories"]):
        raise ValueError("Нужны полные пути каталогов без шаблонов")
    return extra


def agent_start_turn(db, request, agent, scope, bridge, window):
    uid, aid, pid, chat, _ = scope
    db.execute("UPDATE code_chats SET new_draft = 0 WHERE agent_id = ? AND project = ? AND session_id = ?",
               (aid, pid, chat))
    member = uid if agent["user_id"] != uid else None
    initiator_back = bridge.initiated(aid, chat, member, pid)
    owner_back, owner_accepted = bridge.owner_turn(aid, chat, pid, request if member is None else None)
    queue = bridge.watch(aid, chat, bridge.tag(request.state.digest), uid, window(request), pid)
    return initiator_back, owner_back, owner_accepted, queue


def agent_accepted_turn(db, owner, scope, data, accepted, now):
    _, aid, pid, chat, engine = scope
    turn = data.get("turn")
    accepted(turn)
    if engine == "studio":
        stamp = now()
        db.execute("INSERT INTO code_chats(user_id,agent_id,project,session_id,state,created,updated,engine)"
                   " VALUES(?,?,?,?,'open',?,?,'studio') ON CONFLICT(agent_id,session_id) DO NOTHING",
                   (owner, aid, pid, chat, stamp, stamp))
    return "turn", {"turn": turn if isinstance(turn, str) else None}


def agent_ack_options(link, body):
    if not recovered_ids(body.items):
        raise ValueError("items")
    if link and link.hello.get("unsent_recovery"):
        options = {"items": body.items, "passive": True}
        if body.versions:
            options["versions"] = body.versions
        return options


def agent_resume(data, uid):
    unsent = unsent_messages(data.get("unsent"), uid)
    if data.get("running") is not True:
        return False, unsent
    return True, ("unsent", {"unsent": unsent}) if unsent else None


def agent_answer_options(link, body, aid, chat, pid, windows):
    options = dict(request_id=body.request_id, decision=body.decision, message=body.message, answers=body.answers)
    if link is not None and link.hello.get("answer_takeover"):
        options["watched"] = windows(aid, chat, pid)
    return options
