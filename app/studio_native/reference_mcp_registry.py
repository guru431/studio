"""Эталон выбора серверов и инструментов MCP, изменения настроек и проверки перед вызовом."""
from .reference_agent_json import json_decode, json_encode
from .reference_dialog_rules import mcp_search_allowed
from .reference_discovery import mcp_defaults, mcp_offers
from .reference_mcp_catalogue import mcp_record_offers
from .reference_mcp_exchange import mcp_rows_query, mcp_present_ids, mcp_visible_tools, mcp_discovered, mcp_policy_rows
from .reference_mcp_session import mcp_chat_tools, mcp_catalog_tools
from .reference_tool_policy import mcp_keep_fields, mcp_updated_fields, mcp_same_server


def mcp_saved_fields(body, old, forbidden, handlers):
    secret, address, encrypt, invalid = handlers
    keep = mcp_keep_fields(body)
    prior = secret(old) if old is not None and keep else {}
    moved = bool(prior) and address(body.url) != address(old["url"])
    token, headers = mcp_updated_fields(body, prior, moved, forbidden)
    encrypted = None
    if mcp_same_server(body, old):
        try:
            prior = prior if keep else secret(old)
        except invalid:
            prior = {}
        if (token, headers) == (prior.get("token"), prior.get("headers", {})):
            encrypted = old["secret_enc"]
    if encrypted is None:
        encrypted = encrypt(json_encode({"token": token, "headers": headers}))
    return body.name.strip(), body.url, encrypted, int(body.enabled)


def mcp_add_server(db, uid, values, maximum):
    cursor = db.execute("INSERT INTO mcp_servers(name,url,secret_enc,enabled,protected,dialog_default,"
                        "default_new_tool_policy,user_id) SELECT ?,?,?,?,?,?,?,?"
                        " WHERE (SELECT count(*) FROM mcp_servers WHERE user_id IS ?) < ?",
                        (*values, uid, uid, maximum))
    return cursor.lastrowid if cursor.rowcount else None


def mcp_change_server(db, uid, sid, prior, values, protected, protect):
    db.execute("SAVEPOINT protect_mcp_source")
    try:
        db.execute("UPDATE mcp_servers SET name=?,url=?,secret_enc=?,enabled=?,protected=?,dialog_default=?,"
                   "default_new_tool_policy=? WHERE id=? AND user_id IS ?", (*values, sid, uid))
        if values[1] != prior["url"]:
            db.execute("DELETE FROM mcp_catalog_reviews WHERE server_id = ?", (sid,))
        if protected and not prior["protected"]:
            protect(sid)
    except BaseException:
        db.execute("ROLLBACK TO protect_mcp_source")
        raise
    finally:
        db.execute("RELEASE protect_mcp_source")


def mcp_catalog_rule(db, sid):
    row = db.execute("SELECT s.default_new_tool_policy, r.approved, r.observed FROM mcp_servers s"
                     " LEFT JOIN mcp_catalog_reviews r ON r.server_id = s.id"
                     " WHERE s.id = ? AND s.user_id IS NULL", (sid,)).fetchone()
    if row is None or row["default_new_tool_policy"] == "inherit":
        return "inherit", {}, {}
    return row["default_new_tool_policy"], json_decode(row["approved"] or "{}"), json_decode(row["observed"] or "{}")


def mcp_load_selection(db, uid, raw, gate):
    ids = json_decode(raw)
    if not ids:
        return []
    return mcp_present_ids(ids, db.execute(*mcp_rows_query(uid, gate(uid), False, ids)))


def mcp_dialog_set(db, uid, row, conn, maximum, gate):
    explicit = mcp_load_selection(db, uid, row["mcp_ids"], gate)
    if row["mcp_model_sid"] is None and (conn is None or not conn.proxied or conn.cleaner):
        return explicit
    off = set(json_decode(row["mcp_off"]))
    servers = db.execute(*mcp_rows_query(uid, gate(uid), True, None))
    return mcp_defaults(explicit, servers, off, maximum)


def _catalog(db, uid, item, catalog, allowed):
    sid = item["id"]
    rules = {}
    if item["user_id"] is None:
        rules = mcp_policy_rows(db.execute("SELECT tool, open_world, confirm FROM mcp_tool_policy WHERE server_id = ?",
                                           (sid,)))
    mode, approved, _ = mcp_catalog_rule(db, sid)
    visible = mcp_visible_tools(catalog.tools, uid, sid, allowed)
    return rules, (mode, approved), visible


def mcp_catalog_selection(db, uid, item, catalog, allowed, hints):
    rules, policy, visible = _catalog(db, uid, item, catalog, allowed)
    return rules, mcp_catalog_tools(visible, rules, policy, hints)


def mcp_install_offers(db, state, items, found, selection, limits, handlers):
    off, on, upload, web = selection
    cap, described, part, maximum = limits
    allowed, hints, count, note = handlers
    for item, session, catalog in zip(items, state.sessions, found):
        if not mcp_discovered(state, item, session, catalog):
            continue
        rules, policy, visible = _catalog(db, state.uid, item, catalog, allowed)
        sid = item["id"]
        selected = off.get(sid, ()), on.get(sid, ()), upload
        candidates = mcp_chat_tools(visible, rules, policy, hints, selected,
                                    web, item["user_id"] is None and not item["protected"])
        offers, trimmed = mcp_offers(item["name"], candidates, state.calls, (cap, described, part, maximum))
        mcp_record_offers(state, item["name"], session, catalog, offers, trimmed, (cap, count, note))


def mcp_permitted_source(uid, conn, item, chat, handlers):
    mcp_trusted, api_trusted, lookup, http_error = handlers
    if chat["protected_used"] and not mcp_trusted(item):
        return False
    if not item["protected"]:
        return True
    if conn is not None:
        return api_trusted(conn)
    sid = chat["mcp_model_sid"]
    if sid is None:
        return False
    try:
        return mcp_trusted(lookup(uid, sid))
    except http_error as error:
        if error.status_code != 404:
            raise
        return False


def mcp_call_access(state, session, tool, spec, unified, handlers):
    sources, allowed, lookup, web_allowed = handlers
    chat = state._chat()
    if chat is None or session.sid not in sources.dialog_servers(state.uid, chat, state.conn):
        return "server"
    off, _ = sources.tool_state(chat["mcp_tools_off"])
    if tool in off.get(session.sid, ()):
        return "off"
    if not allowed(state.uid, session.sid, tool):
        return "denied"
    item = lookup(state.uid, session.sid)
    if not item["enabled"] or not state._allowed_source(item, chat):
        return "protected"
    rules = sources.policy(session.sid) if session.owner_id is None else {}
    hint, refusal = state._offered(item, spec, rules, bool(chat["web"]) and not chat["protected_used"]
                                   and web_allowed(state.conn))
    if refusal is not None:
        return "web"
    if not mcp_search_allowed(unified, hint, item["protected"]):
        return "search"
    return item, chat
