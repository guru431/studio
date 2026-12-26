"""Эталон сообщений MCP, планов передачи, истории заданий и повторного использования результатов."""
import math
import re

from .reference_arguments import clean_text
from .reference_gallery import mcp_photo_metadata
from .reference_speech import speech_parts


def rpc_payload(seq, method, params, notification):
    payload = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        payload["params"] = params
    if not notification:
        payload["id"] = seq
    return payload


def rpc_initialized(result, protocols):
    version = result.get("protocolVersion")
    if version not in protocols:
        return None
    instructions = result.get("instructions")
    capabilities = result.get("capabilities")
    return (version, instructions if isinstance(instructions, str) and instructions.strip() else None,
            capabilities if isinstance(capabilities, dict) else {})


def mcp_contract_flags(features, tools):
    contracts = {"files": features.files is not None, "user_files": bool(features.user_files), "status": features.status}
    if features.jobs and any(tool["name"] == "job_list" for tool in tools):
        contracts["jobs"] = True
    return contracts


def mcp_output(result, mimes, limits, only_images, empty, json_head):
    text_max, image_max, count = limits
    text = "\n".join(block["text"] for block in result.get("content", [])
                     if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str))
    failed = bool(result.get("isError"))
    unknown = failed and "unknown tool" in text.lower()
    if result.get("structuredContent") is not None:
        room = text_max - len(text) - 1
        text += "\n" + json_head(result["structuredContent"], room)
    images = [(block["data"], block["mimeType"]) for block in result.get("content", [])
              if isinstance(block, dict) and block.get("type") == "image" and isinstance(block.get("data"), str)
              and block.get("mimeType") in mimes and len(block["data"]) <= image_max]
    images = [] if failed else images[:count]
    text = text or (only_images if images else empty)
    return unknown, text, images


def copied_results(steps, sid, stamp):
    return {entry.get("aid") or entry.get("path"): entry["local_media"] for previous in steps
            if previous.get("sid") == sid and previous.get("stamp") == stamp
            for entry in previous.get("files", []) if entry.get("local_media")}


def mcp_upload_ranges(total, offered, maximum):
    if type(offered) is not int or offered < (64 << 10):
        return None
    chunk = min(offered, maximum)
    plan = []
    for start in range(0, total, chunk):
        end = min(start + chunk, total)
        plan.append((start, end, f"bytes {start}-{end - 1}/{total}", math.ceil((end - start) / (512 << 10))))
    return plan


def mcp_run_arguments(tool, arguments, files, replay):
    args = {key: value for key, value in arguments.items() if key not in files}
    if replay:
        args = {key: value for key, value in args.items() if key in tool["schema"].get("properties", {})}
    return args


def mcp_speech_parts(tool, text, maximum, count):
    cap = tool["schema"].get("properties", {}).get("text", {}).get("maxLength")
    limit = min(cap, maximum) if type(cap) is int and cap > 0 else maximum
    if len(text) <= limit:
        return []
    parts = speech_parts(text, limit) if len(text) <= count * limit else []
    return parts if parts and len(parts) <= count else None


def mcp_job_initial(section, args, source, mask, batch, video, limit):
    text = "\n\n".join(batch["parts"]) if batch else args.get("text")
    prompt = clean_text(args.get("prompt") or text, 24_000)
    model = clean_text(args.get("model"), limit)
    metadata = {}
    if section == "photo":
        if source is not None:
            metadata["source_media_id"] = source
        if mask is not None:
            metadata["mask_media_id"] = mask
        size = args.get("size")
        if isinstance(size, str) and re.fullmatch(r"[1-9][0-9]{0,4}x[1-9][0-9]{0,4}", size):
            metadata["size"] = size
        seed, strength = args.get("seed"), args.get("strength")
        if type(seed) is int and 0 <= seed <= 2**53 - 1 and args.get("n", 1) == 1:
            metadata["seed"] = seed
        if type(strength) in (int, float) and 0 <= strength <= 1:
            metadata["strength"] = strength
    initial = {"photo": metadata} if metadata else {}
    if batch:
        initial["speech_batch"] = batch
    if section == "video" and video:
        initial["video"] = {"source_media_id": source,
                            "arguments": {key: value for key, value in args.items() if key not in {"artifact_id", "prompt"}}}
    return prompt, model, initial


def mcp_job_finish(section, output, previous, data, saved, progress, required):
    missing, retryable, now = progress
    batch = previous.get("speech_batch")
    output["files"] = previous.get("files", []) + saved if batch else saved
    if retryable:
        output["retry_artifacts"] = retryable
    if section == "photo":
        output["photo"] = mcp_photo_metadata(output | previous)
        if isinstance(data, dict) and len(saved) == 1:
            seed = data.get("seed")
            if type(seed) is int and 0 <= seed <= 2**53 - 1:
                output["photo"]["seed"] = seed
    elif section == "video":
        metadata = previous.get("video")
        if metadata is not None:
            metadata["finished"] = now
            seed = data.get("seed") if isinstance(data, dict) else None
            if type(seed) is int and 0 <= seed <= 2**53 - 1:
                metadata["seed"] = seed
            output["video"] = metadata
    audio_missing = batch and not any(file["mime"].startswith("audio/") for file in saved)
    if batch and not audio_missing and not missing and batch["parts"][1:]:
        output["speech_batch"] = {**batch, "parts": batch["parts"][1:]}
    required_missing = required and not any(file["mime"].startswith(required) for file in saved)
    failed = audio_missing or required_missing or (missing and (batch or not (saved or output["text"])))
    return ("failed" if failed else "completed",
            "MCP не вернул аудио для части озвучки" if audio_missing else
            "Часть файлов MCP не удалось сохранить" if missing and output["files"] else
            "Файлы MCP не удалось сохранить" if missing else
            "MCP не вернул файл результата" if required_missing else "")
