"""Эталон проверок настройки диалога, отправки в MCP и снимков разделов."""
from .reference_agent_json import json_bytes
from .reference_digests import sha256_hex
from .reference_chat import model_usage
from .reference_generation import reported_params
from .reference_requests import sane_text
from .reference_streaming import accumulate_usage
from .reference_snapshots import shared_pages, shared_segments, shared_translation
from .reference_share_views import shared_speech, shared_item


def dialog_profile_target(body):
    sent = body.model_fields_set
    model = body.model if (body.model or "").strip() else None
    if ("connection_id" in sent and body.connection_id is not None) or ("model" in sent and model is not None):
        return body.connection_id, model


def dialog_profile_issue(body, row, destination, conn, item, controls, checks):
    web_allowed, thinking_mode, effort_ok = checks
    if body.web:
        if conn is not None and conn.cleaner:
            return "cleaner"
        if row["protected_used"] or (item is not None and item["protected"]):
            return "protected"
        if not web_allowed(conn):
            return "cleaner_web"
        if destination["mcp_model_sid"] is not None and not controls["mcp_ok"]:
            return "tools"
    if body.thinking is not None:
        if not (thinking_mode(conn, destination["model"]) if conn is not None else controls["thinking_ok"]):
            return "thinking"
    if "effort" in body.model_fields_set:
        supported = effort_ok(conn) if conn is not None else body.effort in controls["effort_levels"]
        if body.effort is not None and not supported:
            return "effort"


def dialog_tool_support(ids, changes, row, conn):
    return not (ids and not changes.get("mcp_model_sid", row["mcp_model_sid"])
                and (conn is None or not conn.proxied or conn.cleaner))


def dialog_skill_valid(body):
    return not ((body.skill_id is not None and (body.skill_keep or body.regenerate))
                or (body.skill_keep and body.edit is None))


def dialog_pending_model(payload, model, sid, conn):
    if model != payload["model"] or sid != payload.get("mcp_model_sid"):
        return False
    return sid is not None or (conn is not None and conn.id == payload["conn_id"] and conn.proxied and not conn.cleaner)


def dialog_mcp_usage(task, text, usage, reply, silent, started, now):
    text = sane_text(text)
    if not silent:
        task.gen_sec = (task.gen_sec or 0.) + max(0., now() - started)
        task.applied_parameters.update(reported_params(reply.get("applied_parameters")))
        spent = model_usage(usage)
        task._report_tokens(spent)
        accumulate_usage(task.usage, spent)
    return text


def dialog_end_round(ending, calls, text, continuing, constructor):
    if continuing is not None and not ending:
        ending = "stop" if text.strip() or continuing else None
    return None, ending, [constructor(*call) for call in calls], text


def dialog_tool_batch(calls, constructor):
    return [constructor("", name, args) for name, args in calls]


def dialog_shared_record(kind, row, content, uid, source, media, display):
    terminal, placeholder = display
    title, attach = "", None
    item = {"kind": kind}
    if kind == "transcripts":
        item.update(duration=row["duration"], segments=shared_segments(content))
        title, attach = row["name"], row["listen_media_id"] or row["source_media_id"]
    elif kind == "translations":
        item.update(shared_translation(row, *content))
        title, attach = row["name"], row["source_media_id"]
    elif kind == "scans":
        item["pages"] = shared_pages(content)
        title, attach = row["name"], row["source_media_id"]
    elif kind in ("speeches", "speech_chats"):
        records = shared_speech([row] if kind == "speeches" else row, terminal, uid, media)
        if records is None:
            return "running", None
        if not records:
            return "empty", None
        item["records"] = records
        title = records[0]["text"][:80]
    else:
        if row["state"] != "done" or not row["media_id"]:
            return "waiting", None
        shown = media(uid, row["media_id"])
        if shown is None:
            return "gone", None
        item.update(prompt=row["prompt"], model=row["model"], file=shown)
        key = "size" if kind == "images" else "seconds"
        item[key] = row[key]
    return None, shared_item(item, title, placeholder, media(uid, attach) if source else None)


def mcp_upload_start(total, mime, name):
    args = {"size": total, "mime_type": mime, "storage": "local"}
    if name:
        args["name"] = name
    return args


def mcp_upload_verified(part, aid, end):
    return (isinstance(part, dict) and part.get("id") == aid
            and (part.get("received") == end if end is not None else part.get("ready") is True))


def mcp_upload_checksum(data):
    return json_bytes({"sha256": sha256_hex(data)})


def mcp_file_delivery(current, protected, preview, mime, inline):
    if preview:
        return "preview" if current and not protected else "gone"
    if current:
        return "inline" if mime in inline else "download"
    return "remote"


def mcp_search_allowed(unified, hint, protected):
    return not (unified and (not hint["open_world"] or hint["confirm"] is not None or protected))


def mcp_section_gate(selected, uid, sid, closed, rules, allowed, effective):
    result = []
    for declaration in selected:
        name, tool, _ = declaration
        if sid is not None and not allowed(uid, sid, name):
            continue
        if closed and effective(tool, rules.get(name))["open_world"]:
            continue
        result.append(declaration)
    return result
