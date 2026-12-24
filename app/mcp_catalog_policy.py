"""Administrator review of tool contracts announced by a shared MCP server."""
import json

import security
import state
from studio_native import core


def _pack(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def signature(tool):
    declaration = {key: tool[key] for key in ("name", "description", "title", "inputSchema", "outputSchema",
                                              "annotations", "_meta") if key in tool}
    return security.digest(_pack(declaration))


def inventory(tools):
    return core.catalog_inventory(tools, signature)


def rule(sid):
    row = state.DB.execute("SELECT s.default_new_tool_policy, r.approved, r.observed FROM mcp_servers s"
                           " LEFT JOIN mcp_catalog_reviews r ON r.server_id = s.id"
                           " WHERE s.id = ? AND s.user_id IS NULL", (sid,)).fetchone()
    if row is None or row["default_new_tool_policy"] == "inherit":
        return "inherit", {}, {}
    return row["default_new_tool_policy"], json.loads(row["approved"] or "{}"), json.loads(row["observed"] or "{}")


def state_for(tool, mode, approved):
    if mode == "inherit" or approved.get(tool["name"], {}).get("signature") == signature(tool):
        return "inherit"
    return mode


def observe(sid, catalog):
    return bool(state.DB.execute("INSERT INTO mcp_catalog_reviews(server_id, observed) VALUES (?, ?)"
                                 " ON CONFLICT(server_id) DO UPDATE SET observed = excluded.observed"
                                 " WHERE observed IS NOT excluded.observed", (sid, _pack(catalog))).rowcount)


def version(catalog, endpoint, approved):
    return security.digest(_pack([catalog, endpoint, approved]))


def approve(sid, catalog):
    packed = _pack(catalog)
    state.DB.execute("INSERT INTO mcp_catalog_reviews(server_id, approved, observed) VALUES (?, ?, ?)"
                     " ON CONFLICT(server_id) DO UPDATE SET approved = excluded.approved, observed = excluded.observed",
                     (sid, packed, packed))
