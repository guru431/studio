"""Эталон настроек диалога, подсказок и выбора параметров модели."""
import json

from .reference_generation import thinking_params
from .reference_preferences import tool_state
from .reference_providers import effort_params


def reasoning_options(row, mode, mcp_thinking, provider):
    enabled = bool(row["thinking"])
    override = json.loads(row["sampling"] or "{}").get("reasoning_effort")
    level = override if override is not None else row["effort"]
    if mode is None:
        params = {"reasoning_effort": level}
        if mcp_thinking:
            return enabled, params | {"thinking": enabled}
        return None, params
    if mode:
        params = thinking_params(mode, enabled, level)
        if enabled and override and mode == "template":
            params["reasoning_effort"] = override
        return enabled, params
    params = effort_params(provider, level) if provider and level is not None else {}
    if override and not params:
        params["reasoning_effort"] = override
    return None, params


def dialog_settings(row, thinking, levels, ids, key):
    off, on = tool_state(row["mcp_tools_off"], key)
    return {
        "thinking": bool(row["thinking"]), "thinking_ok": bool(thinking),
        "effort": row["effort"], "effort_levels": levels, "effort_ok": bool(levels),
        "sampling": json.loads(row["sampling"] or "{}"),
        "mcp_ids": ids, "mcp_off": json.loads(row["mcp_off"]),
        "mcp_tools_off": {str(sid): sorted(names) for sid, names in off.items()},
        "mcp_tools_on": {str(sid): sorted(names) for sid, names in on.items()},
    }


def dialog_attachments(atts):
    files = [a for group in atts.values() for a in group]
    docs = [a["id"] for a in files if a["kind"] == "document"]
    linked = {a["source_transcript_id"] for a in files if a["source_transcript_id"] is not None}
    return files, docs, linked


def model_probe(items, wire):
    item = next((item for item in items if item["id"] == wire), {})
    parameters = item.get("parameters", {})
    return parameters, bool(item) and not parameters


def profile_suggestions(items):
    return [{"title": s["title"], "text": s["text"], "source": "profile"} for s in items]
