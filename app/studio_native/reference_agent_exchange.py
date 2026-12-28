"""Проверки хода, приём частей Studio CLI и обработка кадров после знакомства."""
import hashlib
from .reference_relay import cli_part, ID
from .reference_turn_wire import turn_choice, turn_support
from .reference_agent_turns import agent_turn_request


def cli_delivery(frame, pending, discarding, free, limits, start):
    part = cli_part(frame, pending, discarding, free, limits)
    if part is None:
        return None
    rid, action, first, complete = part
    request = pending.get(rid)
    if action != "accept":
        if request and action != "invalid":
            request.task.cancel()
        return rid, action, 0
    if first is not None:
        request = pending[rid] = start(rid, first)
    chunk = frame["body"]
    request.parts += 1
    request.size += len(chunk)
    request.complete = complete
    request.queue.put_nowait((chunk, complete))
    return rid, action, len(chunk)


def cli_response(rid, fields):
    return {"t": "studio_api", "id": rid, **fields}


def agent_session_tag(digest):
    return hashlib.sha256(("studio-code\0" + digest).encode()).hexdigest()[:32]


def agent_device_name(row, digest):
    kind = "телефон" if row is not None and row["mobile"] else "браузер"
    return f"{kind} {agent_session_tag(digest)[:6]}"


def agent_request_frame(rid, op, session, args):
    return {"t": "req", "id": rid, "op": op, "session": session, **args}


def agent_reply_data(frame):
    if frame.get("ok") is True:
        data = frame.get("data")
        return data if isinstance(data, dict) else {}


def agent_pending(pending, rid):
    future = pending.get(rid) if isinstance(rid, str) else None
    return future if future is not None and not future.done() else None


def phone_scope(aid, item):
    turn = item.get("turn")
    if isinstance(turn, str) and ID.fullmatch(turn):
        return turn, (aid, item["project"], item["chat"])


def agent_text_valid(body, limit):
    return bool(body.text.strip() or body.images or body.attachments) and len(body.text) <= limit


def agent_rights(access, engine, allowed, features):
    if access is not None and access not in allowed[engine]:
        raise ValueError("такого режима доступа нет у помощника")
    return access == "danger-full-access", engine in features and access not in (None, "default")


def agent_turn_plan(op, body, settings, hello, scope, files, studio_catalog):
    images, attachments = files
    engine = scope[-1]
    if hello is not None:
        reason = turn_support(hello, body.access is not None, images, attachments)
        if reason:
            raise ValueError("unsupported", reason)
        catalog = studio_catalog() if engine == "studio" else hello if engine == "claude" else hello.get(engine, {})
        problem = turn_choice(catalog, body.model, body.effort)
        if problem:
            raise ValueError(problem, "")
    key = (*scope, body.request_id) if body.request_id is not None else None
    try:
        return key, agent_turn_request(op, body, settings, hello, key, images, attachments)
    except ValueError as exc:
        raise ValueError("invalid", str(exc)) from None


def agent_shared_args(args, scope, project, op, viewer, read_ops):
    if op not in ("projects", "activity") and project is None:
        raise ValueError("project")
    args["shared_projects"] = [project] if project is not None else scope
    if viewer:
        if op not in read_ops or args.get("additional_directories"):
            raise ValueError("viewer")
        args["shared_readonly"] = True


def agent_notice(aid, project, chat):
    return f"code/{aid}/{project}/{chat}", f"code-{chat}"


def agent_notice_owner(initiators, aid, owner, project, chat, projects):
    started = initiators.get((aid, project, chat))
    member = started.user_id if started is not None else None
    if member is None:
        return owner
    return member if project in projects(member, aid) else None
