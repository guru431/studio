"""Разбор выбора MCP и набора инструментов для диалога."""
import json


def tool_names(raw, maximum) -> dict:
    """{sid: [имена]} из PATCH: ключ — id сервера, имена — по mcp_client.NAME, не больше 16×128."""
    import re
    if not isinstance(raw, dict):
        raise ValueError("tools")
    for sid, names in raw.items():
        if (not isinstance(sid, str) or not re.fullmatch(r"[1-9][0-9]{0,17}", sid)
                or not isinstance(names, list) or len(names) > maximum
                or any(not isinstance(n, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", n) for n in names)):
            raise ValueError("tools")
    return {sid: sorted(set(names)) for sid, names in raw.items() if names}


def mcp_patch(row, ids, off, tools, on, key, maximum):
    changes = {}
    for key_name, values in (("ids", ids), ("off", off)):
        if values is not None and (not isinstance(values, list) or any(type(v) is not int for v in values)
                                   or len(set(values)) != len(values)):
            raise ValueError(key_name)
    if ids is not None:
        changes["mcp_ids"] = json.dumps(ids)
    if off is not None or ids is not None:
        off = json.loads(row["mcp_off"]) if off is None else off
        ids = json.loads(row["mcp_ids"]) if ids is None else ids
        changes["mcp_off"] = json.dumps(sorted(set(off) - set(ids)))
    if tools is not None or on is not None:
        current = json.loads(row["mcp_tools_off"])
        old = current.pop(key, {})
        tools = current if tools is None else tool_names(tools, maximum)
        on = old if on is None else tool_names(on, maximum)
        changes["mcp_tools_off"] = json.dumps({**tools, **({key: on} if on else {})}, sort_keys=True)
    if any(changes.get(k, row[k]) != row[k] for k in ("mcp_ids", "mcp_off", "mcp_tools_off")):
        changes["web_consent"] = None
    return changes


def tool_state(raw, key) -> tuple[dict, dict]:
    """`chats.mcp_tools_off` → (выключенные {sid: set(имён)}, явно включённые {sid: set(имён)}). Явно
    включённые лежат под ключом ON того же JSON: инструмент «с подтверждением» входит в набор хода только так."""
    data = json.loads(raw)
    on = data.pop(key, {})
    return ({int(sid): set(names) for sid, names in data.items()},
            {int(sid): set(names) for sid, names in on.items()})


def media_source(raw, protected):
    source = json.loads(raw)
    return {key: source[key] for key in ("server_id", "tool", "arguments", "voice_id") if key in source} | {
        "protected": protected}
