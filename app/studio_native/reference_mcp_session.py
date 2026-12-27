"""Эталон проверки объявлений и подготовки вызовов MCP."""
import hashlib
import json
import re

from .reference_mcp import mcp_effective


def mcp_ids_valid(ids, maximum):
    return (isinstance(ids, list) and len(ids) <= maximum and all(type(sid) is int for sid in ids)
            and len(set(ids)) == len(ids))


def mcp_name_valid(name):
    return bool(name.strip()) and not any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in name)


def mcp_connection_values(token, headers, previous, forbidden):
    token = token if token is not None else previous.get("token", "")
    kept = previous.get("headers", {})
    headers = kept if headers is None else {k: kept.get(k) if v is None else v for k, v in headers.items()}
    if (len(headers) > 32 or any(v is None or not re.fullmatch(r"[!#$%&'*+.^_\x60|~0-9A-Za-z-]+", k)
                                 or k.lower() in forbidden or len(v) > 8192
                                 or any(not 32 <= ord(c) <= 126 for c in v) for k, v in headers.items())
            or any(not 32 <= ord(c) <= 126 for c in token)):
        return None
    return token, headers


def mcp_session_valid(session):
    return not session or len(session) <= 1024 and all(0x21 <= ord(c) <= 0x7e for c in session)


def mcp_signature(tool):
    declaration = {key: tool[key] for key in ("name", "description", "title", "inputSchema", "outputSchema",
                                              "annotations", "_meta") if key in tool}
    packed = json.dumps(declaration, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(packed.encode("utf-8")).hexdigest()


def mcp_review(tool, mode, approved):
    if mode == "inherit" or approved.get(tool["name"], {}).get("signature") == mcp_signature(tool):
        return "inherit"
    return mode


def mcp_contract_decision(tools, name, offered, confirmed, mode, approved):
    if mode == "inherit":
        return "allow"
    observed = next((tool for tool in tools if isinstance(tool, dict) and tool.get("name") == name
                     and isinstance(tool.get("inputSchema"), dict)), None)
    if observed is not None:
        current = mcp_signature(observed)
        if offered is not None and mcp_signature(offered) != current:
            return "changed"
        decision = mcp_review(observed, mode, approved)
        if decision == "inherit" or (decision == "confirm" and confirmed == current):
            return "allow"
    return "review"


def _text(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ""


def mcp_catalog_tools(tools, rules, policy, hints):
    result = []
    for tool in tools:
        review = mcp_review(tool, *policy)
        if review == "deny":
            continue
        hint = mcp_effective(tool, rules.get(tool["name"]), *hints)
        result.append({"name": tool["name"], "title": _text(tool.get("title"), 160),
                       "description": _text(tool.get("description"), 2000), "open_world": hint["open_world"],
                       "confirm": hint["confirm"] is not None or review == "confirm"})
    return result


def mcp_chat_tools(tools, rules, policy, hints, selection, web, automatic_source):
    off, on, upload = selection
    candidates = []
    for tool in tools:
        review = mcp_review(tool, *policy)
        if review == "deny":
            continue
        hint = mcp_effective(tool, rules.get(tool["name"]), *hints)
        gated = tool["name"] == upload and hint["confirm"] is not None and tool["name"] not in on
        if tool["name"] in off or hint["open_world"] and not web or gated:
            continue
        automatic = automatic_source and hint["confirm"] is None and review == "inherit"
        candidates.append((tool, hint["open_world"], automatic))
    return candidates


def mcp_without_specs(specs, names):
    return [spec for spec in specs if spec["function"]["name"] not in names]


def mcp_section_tools(tools, allowed):
    by_name = {t["name"]: t for t in tools if isinstance(t, dict) and isinstance(t.get("name"), str)}
    selected = [(name, tool, tool["inputSchema"]) for name, tool in by_name.items() if name in allowed
                and isinstance(tool.get("inputSchema"), dict) and tool["inputSchema"].get("type") == "object"]
    return selected, "artifact_upload" in by_name, {"job_status", "job_result"} <= by_name.keys()


def mcp_cache_put(cache, key, value, maximum):
    cache.pop(key, None)
    cache[key] = value
    while len(cache) > maximum:
        del cache[next(iter(cache))]


def mcp_cache_forget(cache, sid):
    for key in [key for key in cache if key[0] == sid]:
        del cache[key]


def mcp_chat_media(rows):
    return [{key: row[key] for key in ("id", "name", "mime", "size", "created")} for row in rows]
