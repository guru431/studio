"""Эталон листания каталога и выбора серверов MCP."""
from .reference_discovery import mcp_page, mcp_tool_valid
from .reference_agent_json import json_decode


class McpPages:
    def __init__(self, kind, maximum, limits):
        self.kind, self.maximum, self.limits = kind, maximum, limits
        self.found, self.seen, self.cursor = [], set(), None

    def request(self):
        return f"{self.kind}/list", {"cursor": self.cursor} if self.cursor else {}

    def accept(self, result):
        error, page, self.cursor, trimmed = mcp_page(result, self.kind, self.seen,
                                                     self.maximum - len(self.found), self.limits)
        if error:
            return error, None
        self.found.extend(page)
        if self.cursor is None:
            return None, (self.found, trimmed)
        self.seen.add(self.cursor)
        return None, None


def mcp_row_query(uid, sid, gate):
    scope = "user_id IS ?" if gate is None else "(user_id IS ? OR user_id IS NULL)"
    clause, args = ("", ()) if gate is None else gate
    return f"SELECT * FROM mcp_servers WHERE id=? AND {scope}{clause}", [sid, uid, *args]


def mcp_rows_query(uid, gate, enabled_only, ids):
    enabled = " AND enabled=1" if enabled_only else ""
    clause, args = gate
    columns = "*" if ids is None else "id"
    query = f"SELECT {columns} FROM mcp_servers WHERE (user_id IS ? OR user_id IS NULL){enabled}{clause}"
    if ids is None:
        return query + " ORDER BY user_id IS NULL, id", [uid, *args]
    return query + f" AND id IN ({','.join('?' * len(ids))})", [uid, *args, *ids]


def mcp_present_ids(ids, rows):
    found = {r[0] for r in rows}
    return [sid for sid in ids if sid in found]


def mcp_reached_query(reached):
    if not reached:
        return None
    marks = ",".join("?" * len(reached))
    return f"SELECT 1 FROM mcp_servers WHERE protected = 1 AND id IN ({marks}) LIMIT 1", list(reached)


def mcp_enabled_sources(servers, ids, allowed, chat):
    enabled = {item["id"]: item for item in servers}
    return [enabled[sid] for sid in ids if sid in enabled and (allowed is None or allowed(enabled[sid], chat))]


def mcp_session_current(session, item):
    return not ((not item["enabled"] and not session.disabled_ok) or item["url"] != session.url
                or item["secret_enc"] != session.stamp)


def mcp_session_result(session, result):
    session.error = result.get("error")
    if "error" in result or not isinstance(result.get("result"), dict):
        return None
    return result["result"]


def mcp_check_tools(tools):
    return {"tools": [tool.get("name", "") for tool in tools if isinstance(tool, dict)]}


def mcp_visible_tools(tools, uid, sid, allowed):
    return [tool for tool in tools if mcp_tool_valid(tool, False) and allowed(uid, sid, tool["name"])]


def mcp_valid_catalog(tools):
    return all(mcp_tool_valid(tool, True) for tool in tools)


def mcp_discovered(state, item, session, catalog):
    if isinstance(catalog, str):
        state.failed.append((item["name"], catalog))
        return False
    state.found.append((item, session, catalog))
    if item["user_id"] is None and item["protected"]:
        state.protected.add(item["id"])
    return True


def mcp_call_arguments(arguments):
    args = json_decode(arguments) if arguments.strip() else {}
    return args if isinstance(args, dict) else None


def mcp_entry(items, key, value, artifact):
    return next((item for item in items if isinstance(item, dict) and item.get(key) == value
                 and (not artifact or "artifact_id" in item["files"])), None)


def mcp_saved_models(rows):
    return {row["section"]: json_decode(row["models"]) for row in rows}


def mcp_policy_rows(rows):
    return {row["tool"]: row for row in rows}


def mcp_call_files(found, session, step, text, file_api, features):
    catalog = next((found for _, srv, found in found if srv is session), None)
    entry = file_api.document_result(step["tool"], text)
    if entry is not None and catalog is not None and features(catalog).files:
        return [entry]
    return []
