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
    return core.mcp_catalog_rule(state.DB, sid)


def state_for(tool, mode, approved):
    return core.mcp_review(tool, mode, approved)


def observe(sid, catalog):
    return bool(core.mcp_observe_catalog(state.DB, sid, _pack(catalog)))


def version(catalog, endpoint, approved):
    return security.digest(_pack([catalog, endpoint, approved]))


def approve(sid, catalog):
    core.mcp_approve_catalog(state.DB, sid, _pack(catalog))
