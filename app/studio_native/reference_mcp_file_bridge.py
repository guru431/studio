"""Эталон отбора файлов чата, допуска их передачи и получения результатов MCP."""
from .reference_agent_json import json_decode
from .reference_attachments import document_result, chat_previews, consent_view
from .reference_dialog_rules import mcp_file_delivery
from .reference_discovery import mcp_candidates
from .reference_mcp_attachments import mcp_result_entry, mcp_result_servers
from .reference_mcp_work import mcp_transfer_candidates, mcp_transfer_tools
from .reference_tool_policy import mcp_copy_allowed


def mcp_file_permissions(uid, data, refused, servers, stamp):
    if not data:
        return {}
    return consent_view(data, ((item["id"], stamp(item["secret_enc"])) for item in servers(uid)), refused)


def mcp_file_candidates(db, task, limit, messages, refused_turns):
    refused = refused_turns(messages(task.chat_id), task.model) - {task.user_message_id}
    attachments, media = mcp_transfer_candidates(task.chat_id, task.user_id, limit)
    return mcp_candidates(db.execute(*attachments), db.execute(*media), refused, limit)


def mcp_file_allowed(db, task, sid, stamp, item, transfer, checks):
    tools, file = transfer
    cleaner, policy, sources, consent, allowed, blocked = checks
    uid = task.user_id
    row = db.execute("SELECT * FROM chats WHERE id = ? AND user_id = ? AND deleted IS NULL",
                     (task.chat_id, uid)).fetchone()
    if row is None or not item["enabled"] or sources.stamp(item["secret_enc"]) != stamp:
        return False
    if cleaner.dialog_routed(uid, row["connection_id"]):
        return False
    if ((row["protected_used"] or file and policy.media_is_protected(uid, file["media_id"]))
            and not policy.mcp_model_trusted(item)):
        return False
    if file and file["key"] == "attachment_id" and cleaner.attachment_routed(file["id"]):
        return False
    if file and db.execute("SELECT 1 FROM attachments WHERE user_id=? AND media_id=? AND cleaner_used=1 LIMIT 1",
                           (uid, file["media_id"])).fetchone():
        return False
    off, _ = sources.tool_state(row["mcp_tools_off"])
    return (sid in sources.dialog_servers(uid, row, task.conn) and consent(row).get(str(sid)) == stamp
            and mcp_transfer_tools(uid, sid, tools, off, allowed, lambda tool: blocked(item, tool, row)))


def mcp_upload_servers(uid, row, conn, upload, consent, checks):
    sources, lookup, invalid, trusted, allowed = checks
    off, _ = sources.tool_state(row["mcp_tools_off"])
    items = []
    for sid in sources.dialog_servers(uid, row, conn):
        try:
            item = lookup(uid, sid)
        except invalid:
            continue
        if (item["enabled"] and (not row["protected_used"] or trusted(item))
                and consent.get(str(sid)) == sources.stamp(item["secret_enc"])
                and upload not in off.get(sid, ()) and allowed(uid, sid, upload)):
            items.append(item)
    return items


def mcp_step_files(uid, row, step, servers, preview, tools, handlers):
    available, allowed, stamp = handlers
    if step.get("files"):
        return chat_previews(step, preview) if preview is not None and not row["protected_used"] else step
    if step.get("kind") != "mcp" or "error" in step:
        return step
    entry = document_result(step.get("tool"), step.get("text", ""), tools)
    if entry is None:
        return step
    if servers is None:
        servers = available(uid, row)
    matches = servers.get(step.get("server"), [])
    if len(matches) != 1 or not allowed(uid, matches[0]["id"], step["tool"]):
        return step
    server = matches[0]
    return {**step, "sid": server["id"], "stamp": stamp(server["secret_enc"]), "files": [entry]}


def mcp_chat_servers(uid, row, connection, sources, servers):
    conn = connection(uid, row["connection_id"])
    sids = set(sources(uid, row, conn))
    return mcp_result_servers(sids, servers(uid, enabled_only=True) if sids else ())


def mcp_copy_source(task, step, allowed, chat_row, lookup, stamp):
    if task.protected or not allowed(task.user_id, step["sid"], step["tool"]):
        return None
    row = chat_row(task.user_id, task.chat_id)
    if row["protected_used"]:
        return None
    server = lookup(task.user_id, step["sid"])
    return server if mcp_copy_allowed(server, step, stamp) else None


def mcp_copy_title(entry, paths, extensions, normalize):
    mime = entry["mime"]
    if "path" in entry:
        _, dot, extension = entry["path"].rpartition(".")
        mime = paths.get(dot + extension.lower(), mime)
    return mime, normalize(entry.get("name") or "result" + extensions.get(mime, ".bin"))


def mcp_locate_result(db, uid, row, position, preview, inline, checks):
    message_id, step, n = position
    resolve, lookup, stamp, allowed = checks
    found = db.execute("SELECT tools FROM messages WHERE id = ? AND chat_id = ?", (message_id, row["id"])).fetchone()
    steps = json_decode(found["tools"] or "[]") if found is not None else []
    if not (0 <= step < len(steps) and isinstance(steps[step], dict)):
        return None
    item = resolve(uid, row, steps[step])
    entry = mcp_result_entry(item, n)
    if entry is None:
        return None
    server = lookup(uid, item["sid"])
    if not server["enabled"] or stamp(server["secret_enc"]) != item.get("stamp"):
        return None
    if not allowed(uid, server["id"], item.get("tool", "")):
        return None
    local = entry.get("local_media")
    current = bool(local and db.execute("SELECT 1 FROM media WHERE id=? AND user_id=?", (local, uid)).fetchone())
    mode = mcp_file_delivery(current, bool(row["protected_used"] or server["protected"]), preview,
                             entry.get("mime"), inline)
    if mode != "gone":
        return mode, local, entry, server, item.get("tool")
