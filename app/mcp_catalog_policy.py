"""Administrator review of tool contracts announced by a shared MCP server."""

import state
from studio_native import core

signature = core.mcp_signature
inventory = core.catalog_inventory
state_for = core.mcp_review
version = core.mcp_catalog_version


def rule(sid):
    return core.mcp_catalog_rule(state.DB, sid)


def observe(sid, catalog):
    return core.mcp_observe_catalog(state.DB, sid, catalog)


def approve(sid, catalog):
    core.mcp_approve_catalog(state.DB, sid, catalog)
