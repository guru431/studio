"""Эталон приёма JSON-RPC, каталогов и запросов разделов MCP."""
import json

from .reference_mcp import chat_attachments, chat_controls, chat_sampling


def mcp_decode(data, depth):
    from .reference import rpc_json
    try:
        return rpc_json(data, depth)
    except ValueError:
        return json.loads(data)


class McpReply:
    def __init__(self, content_type, maximum, depth, seq):
        from .reference import Events
        self.events = Events() if "text/event-stream" in content_type else None
        self.data, self.size = bytearray(), 0
        self.maximum, self.depth, self.seq = maximum, depth, seq

    def _matching(self, data):
        result = mcp_decode(data, self.depth)
        if isinstance(result, dict) and result.get("id") == self.seq:
            return result

    def feed(self, chunk):
        self.size += len(chunk)
        if self.size > self.maximum:
            raise OverflowError("MCP")
        if self.events is None:
            self.data.extend(chunk)
        else:
            for raw in self.events.feed(chunk):
                result = self._matching(raw)
                if result is not None:
                    return result

    def finish(self):
        if self.events is None:
            return self._matching(bytes(self.data))


def mcp_headers(secrets, forbidden, user, session, rpc, headers_type):
    headers = headers_type({key: value for key, value in secrets.get("headers", {}).items()
                            if key.lower() not in forbidden})
    if secrets.get("token"):
        headers["Authorization"] = f"Bearer {secrets['token']}"
    if user is not None:
        headers["X-Studio-User"] = user
    if rpc:
        headers.update({"Accept": "application/json, text/event-stream", "Content-Type": "application/json"})
        if session.session:
            headers["Mcp-Session-Id"] = session.session
        if session.version:
            headers["MCP-Protocol-Version"] = session.version
    return dict(headers)


def mcp_source_card(item, defaults):
    out = {"id": item["id"], "name": item["name"], "shared": item["user_id"] is None}
    if defaults and out["shared"]:
        out["dialog_default"] = bool(item["dialog_default"])
    return out


def mcp_empty_card(source, message):
    status = {"state": "off"} if message is None else {"state": "error", "message": message}
    return {**source, **status, "instructions": None, "tools": [], "prompts": []}


def mcp_full_card(source, found, tools, contracts, chat_files, hint, maximum):
    instructions = (found.instructions or "").strip()[:maximum] or None
    policy = None if hint is None else {"open_world": hint["open_world"], "confirm": hint["confirm"] is not None}
    return {**source, "state": "ok", "instructions": instructions, "tools": tools, "prompts": found.prompts,
            "chat_files": chat_files, "chat_files_policy": policy, "trimmed": found.trimmed, "contracts": contracts}


def mcp_record_offers(state, server, session, catalog, offers, trimmed, limits):
    cap, maximum, note = limits
    for name, tool, spec, open_world, search in offers:
        state.calls[name] = (session, tool["name"], server, tool)
        if open_world:
            state.open_world.add(name)
        if state.web_search_name is None and search:
            state.web_search_name = name
        state.specs.append(spec)
    if trimmed or catalog.trimmed:
        state.notes.append((server, note.format(cap if trimmed else maximum)))
    if offers:
        state.instructions.append((server, catalog.instructions))


def mcp_tool_names(tools):
    return {tool["name"] for tool in tools if isinstance(tool, dict) and isinstance(tool.get("name"), str)}


def mcp_chat_source_card(source, tools, choices, tool, protected, trusted, fields):
    return {**source, "tools": tools if choices else [], "models": choices,
            "protected": protected, "trusted": trusted, **chat_controls(tool if choices else None),
            "attachments": bool(choices) and chat_attachments(tool),
            "sampling": chat_sampling(tool, fields) if choices else [],
            "model_parameters": tool.get("model_parameters", {}) if choices else {}}


def mcp_section_catalog(servers, maximum):
    return {"items": [server for server in servers if server.get("tools") or server.get("unavailable")],
            "max_upload_bytes": maximum}


def mcp_history_query(uid, section, cursor, filtered, video_tools, photo_result, page):
    args = [uid, section]
    extra = ""
    if cursor is not None:
        extra = " AND (created, rowid) < (?, ?)"
        args.extend(cursor)
    has_video = ("EXISTS (SELECT 1 FROM mcp_section_files f JOIN media m ON m.id = f.media_id"
                 " WHERE f.job_id = j.id AND f.user_id = j.user_id AND m.mime LIKE 'video/%')")
    if filtered:
        marks = ", ".join("?" * len(video_tools))
        extra += (f" AND (json_type(j.result, '$.retry_artifacts') = 'array' OR NOT"
                  f" (j.tool IN ({marks}) AND (j.status <> 'completed' OR {has_video})))")
        args.extend(sorted(video_tools))
    if section == "translate":
        extra += " AND json_extract(j.result, '$.translation_id') IS NULL"
    if section == "transcribe":
        extra += (" AND NOT EXISTS (SELECT 1 FROM transcripts t WHERE t.id = j.id AND t.user_id = j.user_id"
                  " AND t.deleted IS NOT NULL)")
    args.append(page + 1)
    sql = ("SELECT j.*, EXISTS (SELECT 1 FROM mcp_section_files f JOIN media m ON m.id = f.media_id"
           " WHERE f.job_id = j.id AND m.mime LIKE 'image/%'"
           f" AND {photo_result}) AS has_photo,"
           f" {has_video} AS has_video, json_array_length(j.result, '$.retry_artifacts') AS retry_files"
           " FROM mcp_section_jobs j WHERE user_id = ? AND section = ?"
           + extra + " ORDER BY created DESC, rowid DESC LIMIT ?")
    return sql, args


def mcp_retry_update(saved, file, mid):
    saved["retry_artifacts"].remove(file)
    if mid is None:
        saved["expired_artifacts"] = saved.get("expired_artifacts", 0) + 1
    else:
        saved["files"].append({"mime": file["mime"], "name": file["name"], "url": f"/api/media/{mid}"})


def mcp_retry_finish(saved):
    if saved["retry_artifacts"]:
        return "Часть файлов MCP не удалось сохранить"
    saved.pop("retry_artifacts")
    return "Срок хранения части файлов MCP истёк" if saved.get("expired_artifacts") else ""
