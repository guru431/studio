"""Согласование версии MCP, проверка ответов и выбор доступных каталогов хода."""
from .reference_mcp_catalogue import mcp_full_card
from .reference_mcp_delivery import mcp_contract_flags, rpc_initialized, rpc_payload
from .reference_mcp_exchange import mcp_enabled_sources
from .reference_mcp_registry import mcp_catalog_selection
from .reference_mcp_session import mcp_session_valid


def mcp_start_request(session, method, params, notification):
    session.seq += 1
    return rpc_payload(session.seq, method, params, notification)


def mcp_response_header(session, method, response, refused):
    if response.status_code == 413:
        raise refused("Запрос больше предела сервера MCP", "too_big", 413)
    if response.status_code not in (200, 202, 204):
        raise refused(f"MCP ответил HTTP {response.status_code}")
    if method == "initialize":
        sid = response.headers.get("mcp-session-id")
        if not mcp_session_valid(sid):
            raise refused("MCP вернул неверный идентификатор сессии")
        session.session = sid


def mcp_session_handshake(session, result, protocol):
    handshake = rpc_initialized(result, ("2024-11-05", "2025-03-26", protocol))
    if handshake is None:
        return False
    session.version, session.instructions, session.capabilities = handshake
    return True


def mcp_cache_key(session, studio_user, stamp):
    user = session.uid
    if session.owner_id is None and user is not None:
        user = studio_user(user, session.sid)
    return session.sid, stamp(session.stamp), user


def mcp_cache_lookup(cache, key, now, lifetime):
    item = cache.get(key)
    if item is not None and now() - item.at < lifetime:
        return item


def mcp_catalog_view(db, uid, item, source, found, hints, handlers):
    allowed, features, files, sources = handlers
    rules, tools = mcp_catalog_selection(db, uid, item, found, allowed, hints)
    contracts = mcp_contract_flags(features(found), tools)
    limit = files.limit_of(found)
    hint = None if limit is None else sources.effective(files.upload_tool(found), rules.get(files.UPLOAD))
    return mcp_full_card(source, found, tools, contracts, limit, hint, sources.INSTRUCTIONS_MAX)


def mcp_discovery_plan(task, chat, web, limits, lookups, factory, periods):
    max_tools, local_max, remote_max = limits
    maximum, is_local, allowed, servers = lookups
    cap = maximum(task.conn, task.model) if task.conn is not None else max_tools
    local = task.conn is not None and task.model is not None and is_local(task.conn, task.model)
    if web is None:
        web = bool(chat["web"]) and not chat["protected_used"]
    web = web and allowed(task.conn)
    items = mcp_enabled_sources(servers(task.uid, enabled_only=True), task.ids, task._allowed_source, chat)
    task.sessions = [factory(item, uid=task.uid) for item in items]
    waits = [periods[0] if item["id"] in task.explicit else periods[1] for item in items]
    return items, waits, bool(web), cap, local_max if local else remote_max


def mcp_review_catalog(session, catalog, expected, policy, sources, refused):
    session.headers()
    sid = session.sid
    mode, approved, _ = policy.rule(sid)
    if mode == "inherit":
        raise refused("Сначала выберите политику новых инструментов", "catalog_policy")
    version = policy.version(catalog, sources.stamp(session.stamp), approved)
    if expected is not None:
        if expected != version:
            raise refused("Каталог инструментов MCP изменился — проверьте его заново", "catalog_changed")
        policy.approve(sid, catalog)
        approved = catalog
        sources.forget(sid)
    return {"version": version, "approved": approved, "observed": catalog}
