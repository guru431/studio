"""Представление записей ленты после проверки владельца."""
import json
import re

MCP_VIDEO_STATES = {"queued": ("queued", "В очереди"), "waiting_gpu": ("queued", "Ожидает GPU"),
                    "running": ("in_progress", "Генерирую"), "saving": ("in_progress", "Сохраняю"),
                    "cancelled": ("cancelled", "Отменено")}
MCP_VIDEO_REPORT = re.compile(
    r"^([1-9][0-9]{0,4}[×x][1-9][0-9]{0,4}), ([0-9]{1,3}(?:\.[0-9]{1,3})?) с(?: \([^)]{1,40}\))?,"
    r" seed ([0-9]{1,16})\."
)


def image_view(row, chain, start, end):
    out = {"id": row["id"], "kind": row["kind"], "state": row["state"], "detail": row["detail"],
           "elapsed": int(max(0, end - start)), "model": row["model"], "prompt": row["prompt"],
           "size": row["size"], "seed": row["seed"], "strength": row["strength"],
           "source_media_id": row["source_media_id"], "mask_media_id": row["mask_media_id"],
           "media_id": row["media_id"], "created": row["created"], "steps": len(chain)}
    for key in ("seed_supported", "model_label"):
        if key in chain[-1]:
            out[key] = chain[-1][key]
    if row["route"]:
        out["connection_id"] = json.loads(row["route"])[0]
    return out


def video_view(row, steps, end, active):
    out = {"id": row["id"], "state": row["state"], "progress": row["progress"], "detail": row["detail"],
           "prompt": row["prompt"], "prompt_source": row["prompt_source"], "seconds": row["seconds"],
           "quality": row["quality"], "smooth": bool(row["smooth"]), "seed": row["seed"], "model": row["model"],
           "source_media_id": row["source_media_id"], "media_id": row["media_id"], "created": row["created"],
           "elapsed": int(max(0, end - row["created"])), "steps": steps}
    if row["sequence_seconds"]:
        out["sequence_seconds"] = row["sequence_seconds"]
        out["assembled_seconds"] = row["assembled_seconds"]
        if row["state"] in active:
            out["media_id"] = None
            out["seconds"] = row["sequence_seconds"]
            out["progress"] = min(99, (100*row["assembled_seconds"] + row["progress"]*row["seconds"]) // out["seconds"])
    return out


def mcp_photo_metadata(result):
    """Поля сохранённой операции и метаданные формата Spark из прежних записей."""
    metadata = dict(result.get("photo") or {})
    match = re.match(r"^([1-9][0-9]{0,4})[×x]([1-9][0-9]{0,4}), ([0-9]{1,3}) шт\., seed ([0-9]{1,16})\.", result.get("text", ""))
    if match:
        width, height, count, seed = match.groups()
        metadata["size"] = f"{width}x{height}"
        if count == "1" and int(seed) <= 2**53 - 1:
            metadata["seed"] = int(seed)
    return metadata


def mcp_photo_view(row):
    metadata = mcp_photo_metadata({"photo": json.loads(row["photo"]) if row["photo"] else {}, "text": row["report"] or ""})
    size, seed = metadata.get("size", ""), metadata.get("seed")
    mask_id = metadata.get("mask_media_id")
    kind = "brush" if mask_id else {"image_edit": "edit", "edit_image": "edit", "upscale_image": "upscale"}.get(row["tool"], "generation")
    step = {"image_id": row["id"], "kind": kind,
            "model": row["model"], "server": row["mcp_server"], "prompt": row["prompt"], "size": size,
            "seed": seed, "mcp_job_id": row["mcp_job_id"], "created": row["created"], "media_id": row["media_id"]}
    status = row["status"]
    progress = {"queued": "В очереди", "waiting_gpu": "Ожидает GPU", "running": "Генерирую", "saving": "Сохраняю"}
    shown = "done" if row["media_id"] else "queued" if status in progress else "cancelled" if status == "cancelled" else "error"
    return {**step, "id": row["id"], "mcp_server": row["mcp_server"], "mcp_server_id": row["server_id"],
            "mcp_tool": row["tool"], "state": shown, "detail": row["error"] or progress.get(status, ""),
            "elapsed": 0, "strength": metadata.get("strength"), "source_media_id": metadata.get("source_media_id"),
            "mask_media_id": mask_id,
            "steps": 1, "chain": [step]}


def mcp_video_view(row, steps, now, active, with_chain):
    metadata = json.loads(row["video"]) if row["video"] else {}
    arguments = metadata.get("arguments", {})
    seconds = arguments.get("seconds")
    seed, size = metadata.get("seed", arguments.get("seed")), None
    if type(seed) is not int or not 0 <= seed <= 2**53 - 1:
        seed = None
    # Spark's older jobs have a report and saved files, with no structured video metadata.
    if match := MCP_VIDEO_REPORT.match(row["report"] or ""):
        size = match[1].replace("x", "×")
        seconds = float(match[2])
        if int(match[3]) <= 2**53 - 1:
            seed = int(match[3])
    source, result = row["source_media_id"], row["media_id"]
    status, detail = ("done", "Готово") if result else MCP_VIDEO_STATES.get(row["status"], ("failed", "Ошибка"))
    finished = metadata.get("finished")
    if status in active:
        finished = now
    out = {"id": row["id"], "mcp_job_id": row["mcp_job_id"], "mcp_server_id": row["server_id"],
           "mcp_server": row["server"], "mcp_tool": row["tool"],
           "state": status, "detail": row["error"] or detail, "progress": None, "prompt": row["prompt"],
           "prompt_source": "given" if row["prompt"] else None, "seconds": seconds, "quality": arguments.get("quality"),
           "smooth": arguments.get("smooth"), "seed": seed, "model": row["model"], "size": size, "source_media_id": source,
           "media_id": result, "created": row["created"],
           "elapsed": int(max(0, finished - row["created"])) if finished is not None else None,
           "steps": steps}
    if with_chain:
        out["mcp_arguments"] = arguments
    return out


def asked_prompt(row) -> str:
    """Промпт запроса ролика: свой шаг цепочки (снимок запроса; столбец prompt шлюз заменяет придуманным),
    у строк без цепочки — столбец, если промпт не придумал шлюз."""
    if row["chain"]:
        steps = json.loads(row["chain"])
        if steps and steps[-1].get("kind") == "video":
            return steps[-1].get("prompt") or ""
    return row["prompt"] if row["prompt_source"] in (None, "given") else ""


def upscale_size(width, height, scale, fast):
    size = (round(width * scale), round(height * scale))
    if max(size) > 4096:
        raise ValueError("Результат должен быть не больше 4096 пикселей по длинной стороне")
    if fast and width * height * 16 > 36_000_000:
        raise ValueError("Для быстрого режима нужен исходник до 2,25 Мп")
    return "{}x{}".format(*size)
