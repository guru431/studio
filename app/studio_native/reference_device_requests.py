"""Параметры устройств, сводка активности, настольные и мобильные команды."""
import json

from .reference_account_changes import cli_device_owners
from .reference_agent_commands import agent_extra_settings
from .reference_agent_dispatch import software_options, usage_options
from .reference_agent_exchange import agent_rights, agent_text_valid
from .reference_agent_feed import activity_devices, activity_sessions, activity_visible, agent_devices
from .reference_agent_files import desktop_operation
from .reference_agent_turns import chat_quota
from .reference_channel import attachment_error
from .reference_desktop_view import desktop_input
from .reference_events import chat_id
from .reference_project_records import agent_activity_scope, agent_inventory
from .reference_turn_wire import turn_limits


def device_catalog_view(rows, uid, links, cli, releases, limits, engines):
    studio = cli.catalog() if cli.allowed(uid) else None
    owners = cli_device_owners(rows, links, studio, cli.allowed)
    return agent_devices(rows, links, uid, owners, studio, *releases, *limits, engines)


def device_activity_sources(db, uid, links, expire):
    expire()
    return activity_devices(agent_inventory(db, uid, False), links)


def device_activity_read(db, uid, aid, data, bridge, access, available):
    agent = access.agent(uid, aid, shared=True)
    shared = agent["user_id"] != uid
    allowed = access.projects(uid, aid) if shared else None
    unread, hidden = agent_activity_scope(db, aid, uid, allowed, available(uid, agent["user_id"]))
    link = bridge.LINKS.get(aid)
    items, projects = activity_sessions(data, link.hello if link else {}, bridge.DEEPSEEK_MODEL_ID,
                                        bridge.OPENCODE_MODEL_ID, unread, hidden)
    return shared, items, projects


def device_activity_finish(items, uid, aid, shared, access):
    allowed = None
    if shared:
        access.agent(uid, aid, shared=True)
        allowed = access.projects(uid, aid)
    return activity_visible(items, allowed)


def device_usage_request(link, aid, engine, model, catalog, require):
    extra = usage_options(link.hello if link is not None else None, engine, model, *catalog)
    if engine != "claude":
        require(aid, engine)
    return extra


def device_reset_usage(request, aid, body, links, code):
    code.own_agent(request, aid)
    if body.engine == "codex":
        code.require_engine(aid, "codex")
    link = links.get(aid)
    capability = "claude_usage_reset" if body.engine == "claude" else "usage_reset"
    if link is not None and not link.hello.get(capability):
        raise code._refuse(409, "unsupported", "обновите мост для сброса лимита")
    return {"engine": body.engine, "idempotency_key": str(body.idempotency_key)}


def device_desktop_request(request, aid, op, values, checks):
    lookup, require = checks
    agent = lookup(request, aid)
    require(aid, "desktop")
    return desktop_operation(op, values, agent["platform"] == "android")


def device_desktop_input(request, aid, body, checks):
    lookup, require, refuse = checks
    android = lookup(request, aid)["platform"] == "android"
    if android:
        require(aid, "desktop_touch")
    data = body.model_dump(exclude_none=True)
    if not desktop_input(data, android):
        message = "Нужны один жест и версия кадра" if android else "Жесты доступны только на телефоне"
        raise refuse(422, "invalid", message)
    return data


def device_software_request(aid, tool, installation, catalog, require):
    required, selector = software_options(tool, installation, *catalog)
    if required:
        require(aid, required)
    return selector


def device_cli_install(request, aid, links, checks):
    owner, require, refuse = checks
    if owner(request, aid)["platform"] == "android":
        raise refuse(409, "unsupported", "На Android Studio CLI встроен в мост")
    require(request.state.user.id)
    if (link := links.get(aid)) and "studio_install" not in link.hello:
        raise refuse(409, "unsupported", "Обновите мост для установки Studio CLI")


def device_chat_start(request, aid, pid, chat, checks):
    import re
    operations, lookup, editable, refuse, require = checks
    operations(request.state.user.id)
    agent = lookup(request, aid)
    operations(agent["user_id"])
    if not re.fullmatch(r"[a-f0-9]{16}", pid):
        raise refuse(422, "project", "неверный проект")
    if chat is not None and not chat_id(chat):
        raise refuse(422, "chat", "неверный чат")
    editable(request, aid, pid)
    if chat is not None:
        require(aid, "chat_fork")
    return agent


def device_new_engine(request, aid, links, checks):
    choose, require, refuse = checks
    engine = choose(request, aid)
    if engine != "claude":
        require(aid, engine)
    elif (link := links.get(aid)) is not None and link.hello.get("claude_installed") is False:
        raise refuse(409, "unsupported", "Установите Claude Code на компьютере")
    return engine


def device_chat_branch(request, aid, chat, features, fork, checks):
    require, engine, owner, feature, refuse = checks
    if fork is None:
        require(aid, "subagents")
    selected = engine(request, aid, chat)
    if fork is None and selected == "antigravity":
        owner(request, aid)
        feature(aid, selected, "subagents")
    elif fork is not None and selected in features:
        feature(aid, selected, "fork_point" if fork.message_id else "fork")
    elif selected in ("deepseek", "antigravity", "pi"):
        raise refuse(409, "unsupported", "Список подагентов недоступен у выбранного помощника")
    elif selected == "opencode":
        require(aid, "opencode_features")
    return selected


def device_fork_slot(recent, now, maximum):
    if not chat_quota(recent, now, maximum):
        return False
    recent.append(now)
    return True


def _counts(link, bridge):
    if link is None:
        return bridge.LIMITS_MAX
    return turn_limits(link.hello, bridge.LEGACY_LIMITS, bridge.LIMITS_MAX)


def device_turn_count(link, bridge, images, attachments, refuse):
    if message := attachment_error(_counts(link, bridge), len(images), len(attachments)):
        raise refuse(422, "invalid", message)


def device_turn_body(raw, aid, bridge, parse, limit, empty, refuse):
    if raw is None:
        raise refuse(413, "too_large", "задание больше предела")
    try:
        body = parse(json.loads(raw))
    except (ValueError, RecursionError):
        counts = _counts(bridge.LINKS.get(aid), bridge)
        raise refuse(422, "invalid", f"нужны текст и до {counts['attachments']} вложений") from None
    if not agent_text_valid(body, limit):
        raise refuse(422, "text", empty)
    link = bridge.LINKS.get(aid)
    device_turn_count(link, bridge, body.images, body.attachments, refuse)
    return body, link


def device_chat_options(request, aid, engine, body, link, catalog, checks):
    owner, feature, capability, refuse = checks

    def rights():
        try:
            owner_only, required = agent_rights(body.access, engine, *catalog)
        except ValueError as exc:
            raise refuse(422, "access", str(exc)) from None
        if owner_only and request is not None:
            owner(request, aid)
        if required:
            feature(aid, engine, "rights")

    if request is None:
        rights()
        if link is not None and not link.hello.get("chat_state"):
            raise refuse(409, "unsupported", "обновите мост для чтения настроек и контекста")
    try:
        settings = agent_extra_settings(link, aid, engine, body, feature, capability)
    except ValueError as exc:
        raise refuse(422, "invalid", str(exc)) from None
    if request is not None:
        rights()
    return settings
