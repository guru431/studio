"""Сверка обработки результатов, моделей и передач MCP."""
from .reference_arguments import history_view
from .reference_binary import base64_data, base64_text
from .reference_mcp import (JOB_ID, blocks, clean_text, declared_models, mcp_artifacts, mcp_file_item,
                            mcp_first_text, valid_model_id)


def mcp_clean_text(value, limit):
    return clean_text(value, limit)


def mcp_user_files(declared, body):
    found = {item["key"]: item for item in body if isinstance(item, dict) and isinstance(item.get("key"), str)
             } if isinstance(body, list) else {}
    return {"items": [mcp_file_item(spec, found.get(spec["key"])) for spec in declared]}


def mcp_section_models(tools, limit, maximum):
    models = [model for tool in tools for model in declared_models(tool, limit, maximum)]
    return list(dict.fromkeys(models))[:maximum]


def mcp_model_settings(tools, sections, saved):
    return {section: {"available": sections.get(section, []), "selected": saved.get(section)}
            for section in tools if section in sections or section in saved}


def mcp_selected_models(models, section, limit):
    if any(not valid_model_id(model, limit) or section != "chat" and model in {"auto", "default"} for model in models):
        return None
    return list(dict.fromkeys(models))


def mcp_tool_error(name, result):
    if not result.get("isError"):
        return None
    data = result.get("structuredContent")
    error = data.get("error") if isinstance(data, dict) else None
    message = clean_text(error.get("message"), 600) if isinstance(error, dict) else ""
    if name == "llm_ask" and isinstance(error, dict) and error.get("code") == "queue_full":
        return message or "Очередь модели MCP занята", "queue_full", 429
    return message or mcp_first_text(result, 600) or "Инструмент MCP вернул ошибку", "mcp", 409


def mcp_job_id(result):
    data = result.get("structuredContent")
    jid = data.get("id") if isinstance(data, dict) else None
    return jid if isinstance(jid, str) and JOB_ID.fullmatch(jid) else None


def mcp_job_status(job, active):
    status = job.get("status") if isinstance(job, dict) else None
    status = status if isinstance(status, str) else None
    error = job.get("error") if isinstance(job, dict) else None
    return {"status": clean_text(status, 80) if status is not None else None, "active": status in active,
            "error": clean_text(error.get("message"), 600) if isinstance(error, dict) else ""}


def mcp_job_result(reply):
    data = reply.get("structuredContent")
    if isinstance(data, dict) and isinstance(data.get("result"), dict):
        return {"structuredContent": data["result"]}


def mcp_inline_audio(result):
    for block in blocks(result):
        mime, encoded = block.get("mimeType"), block.get("data")
        if block.get("type") == "audio" and mime in {"audio/wav", "audio/mpeg"} and isinstance(encoded, str):
            try:
                data = base64_data(encoded)
            except ValueError:
                break
            if data:
                return data, mime


def mcp_upload_payload(data, mime, name):
    args = {"data_base64": base64_text(data), "mime_type": mime}
    if name:
        args["name"] = name
    chunk = 512 << 10
    return args, (len(args["data_base64"]) + chunk - 1) // chunk


def mcp_clone_supported(section, tool, files):
    props = tool["schema"].get("properties", {})
    engine = props.get("engine", {}).get("enum")
    return (section == "speech" and not files and "reference_artifact_id" in tool["files"] and "reference_text" in props
            and isinstance(engine, list) and "clone" in engine)


def mcp_history_files(data, files, extensions):
    sources = iter(mcp_artifacts(data))
    plan = []
    missing = False
    for file in files:
        mime = file["mime"]
        name = clean_text(file.get("name"), 120).replace("\\", "/").rsplit("/", 1)[-1]
        name = name or "result" + extensions.get(mime, ".bin")
        aid = None
        if "url" in file:
            source = next(sources, None)
            if source is None:
                missing = True
                continue
            aid, _, _ = source
        plan.append((file, mime, name, aid))
    return plan, missing


def mcp_history_page(rows, maximum):
    return {"items": [history_view(row, False) for row in rows[:maximum]],
            "next": rows[maximum - 1]["id"] if len(rows) > maximum else None}


def mcp_retry_ids(saved):
    pending = saved.get("retry_artifacts") if isinstance(saved, dict) else None
    if (not isinstance(pending, list) or not pending or not isinstance(saved.get("files"), list)
            or any(not isinstance(f, dict) or not isinstance(f.get("url"), str) for f in saved["files"])
            or any(not isinstance(f, dict) or not all(isinstance(f.get(k), str) for k in ("id", "mime", "name"))
                   for f in pending)):
        return None
    return [file["url"].removeprefix("/api/media/") for file in saved["files"]]
