"""Administrator review of tool contracts announced by a shared MCP server."""

from studio_native import core

signature = core.mcp_signature
inventory = core.catalog_inventory
state_for = core.mcp_review
version = core.mcp_catalog_version
rule = core.mcp_catalog_policy
observe = core.mcp_observe_source
approve = core.mcp_approve_source
