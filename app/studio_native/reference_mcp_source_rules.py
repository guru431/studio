"""Приём контрактов MCP, ограничения загрузки и выбор получателя данных."""
from .reference_mcp import upload_hint


def mcp_observe_tools(session, tools, policy, forget, refused):
    if session.owner_id is None and policy.rule(session.sid)[0] != "inherit":
        session.headers()
        try:
            catalog = policy.inventory(tools)
        except (ValueError, RecursionError):
            raise refused("MCP вернул неверный контракт инструментов", "catalog_changed") from None
        if policy.observe(session.sid, catalog):
            forget(session.sid)
    return tools


def mcp_offer_status(item, tool, rules, web, effective, off):
    hint = effective(tool, rules.get(tool["name"]) if item["user_id"] is None else None)
    return hint, off if hint["open_world"] and not web else None


def mcp_shared_clause(uid, shared):
    if uid is None:
        return "", ()
    clause, args = shared(uid, "mcp", "mcp_servers.id")
    return f" AND {clause}", args


def mcp_address_key(url, ports):
    return url.scheme, url.host, url.port or ports.get(url.scheme), url.path


def mcp_media_header(value, maximum, unquote, validate, invalid, refused):
    if value is None:
        return None
    try:
        if len(value) <= maximum:
            return validate(unquote(value))
    except invalid:
        pass
    raise refused("Неверные параметры инструмента MCP", "invalid", 422)


def mcp_read_restriction(uid, origin, url, restriction, external):
    rule = restriction(uid, origin)
    if rule and external(url):
        return rule


def mcp_section_names(section, tools, refused):
    if section not in tools:
        raise refused("Такого раздела MCP нет", "not_found", 404)
    return tools[section]


def mcp_user_scope(session, user):
    return user(session.uid, session.sid) if session.owner_id is None else f"user:{session.uid}"


def mcp_upload_limit(found, maximum):
    limit = upload_hint(found.tools)
    return None if limit is None else min(limit, maximum)


def mcp_media_tool(found, name):
    return next(t for t in found.tools if isinstance(t, dict) and t.get("name") == name)
