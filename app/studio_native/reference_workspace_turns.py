"""Повторная проверка рабочего места на границах ожиданий."""
from .reference_agent_commands import agent_turn_files
from .reference_agent_exchange import agent_turn_plan
from .reference_bridge_access import bridge_chat_engine
from .reference_bridge_requests import agent_request_result
from .reference_device_requests import device_turn_count
from .reference_workspace_requests import workspace_delivery, workspace_turn_engine


def workspace_engine(db, request, aid, chat, engines, checks):
    own, require, refuse = checks
    selected = request.query_params.get("engine")
    if selected is not None and selected not in engines:
        raise refuse(422, "engine", "неверный помощник")
    agent = own(request, aid)
    try:
        selected = bridge_chat_engine(db, selected, request.path_params.get("pid"), agent, chat)
    except ValueError as exc:
        raise refuse(*exc.args) from None
    if selected == "studio":
        require(request.state.user.id, agent["user_id"])
    return selected


def workspace_turn_files(images, attachments, limit, total, refuse):
    try:
        return agent_turn_files(images, attachments, limit, total)
    except ValueError as exc:
        raise refuse(422, "invalid", str(exc)) from None
    except OverflowError as exc:
        raise refuse(413, "too_large", str(exc)) from None


def workspace_turn_request(request, target, op, body, files, checks, settings, messages):
    aid, pid, chat = target
    bridge, before, options, catalog = settings
    link = bridge.LINKS.get(aid)
    refuse = checks[-1]
    if link is not before:
        device_turn_count(link, bridge, *files, refuse)
    engine = workspace_turn_engine(request, target, op, body, link, checks)
    params = options(aid, engine, body, request)
    scope = request.state.user.id, aid, pid, chat, engine
    try:
        key, args = agent_turn_plan(op, body, params, link.hello if link else None, scope, files, catalog)
    except ValueError as exc:
        issue, reason = exc.args
        message = {"model": messages[0], "effort": messages[1]}.get(issue, reason)
        raise refuse(409 if issue == "unsupported" else 422, issue, message) from None
    return scope, key, args


def workspace_received(request, aid, target, flags, sent, data, checks, links):
    pid, scope = target
    op, catalog, locked = flags
    session, access, cli, refuse, error = checks
    try:
        workspace_delivery(request, aid, pid, scope is not None, locked, sent, (session, access, cli.require, refuse, links))
    except error as exc:
        exc.accepted = data
        raise
    identity = request.state.user.id, sent[0]["user_id"], aid
    return agent_request_result(data, op, catalog, scope, identity, cli.available, access.projects)
