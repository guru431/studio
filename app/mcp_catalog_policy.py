"""Administrator review of tool contracts announced by a shared MCP server."""

import security
import state
from studio_native import core


def _pack(value):
    return core.json_encode(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def signature(tool):
    return core.mcp_signature(tool)


def inventory(tools):
    return core.catalog_inventory(tools, signature)


def rule(sid):
    row = state.DB.execute("SELECT s.default_new_tool_policy, r.approved, r.observed FROM mcp_servers s"
                           " LEFT JOIN mcp_catalog_reviews r ON r.server_id = s.id"
                           " WHERE s.id = ? AND s.user_id IS NULL", (sid,)).fetchone()
    if row is None or row["default_new_tool_policy"] == "inherit":
        return "inherit", {}, {}
    return row["default_new_tool_policy"], core.json_decode(row["approved"] or "{}"), core.json_decode(row["observed"] or "{}")


def state_for(tool, mode, approved):
    return core.mcp_review(tool, mode, approved)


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
