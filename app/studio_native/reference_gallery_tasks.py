"""Новые задания галереи и опрос подключений."""
import json

from .reference_chains import image_step, video_step
from .reference_gallery import asked_prompt


def photo_limit(value, default):
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 2 and 1 <= int(value) <= 16 else default


def photo_choice(gateways, format_, capability):
    for conn, models in gateways:
        for model, option in models.items():
            if option.get("format") == format_ and (not capability or capability in option.get("capabilities", ())):
                return conn, model


def photo_support(kind, option, feature):
    capabilities = option.get("capabilities")
    return kind == "srvllm" and (capabilities is None or feature in capabilities)


def photo_status(job, now):
    end = job.finished_at if job.finished_at is not None else now
    return {"id": job.id, "state": job.state, "detail": job.detail, "model": job.model, "kind": job.kind,
            "elapsed": int(max(0, end - job.started))}


def photo_recovered(row, conn, model, detail, upscale_scale):
    return dict(id=row["id"], user_id=row["user_id"], conn=conn, model=model, prompt=row["prompt"], size=row["size"],
                seed=row["seed"], started=row["created"], state="queued", detail=detail, kind=row["kind"],
                strength=row["strength"] if row["strength"] is not None else 0.65,
                source_media_id=row["source_media_id"], mask_media_id=row["mask_media_id"], resumed=True,
                upscale_scale=upscale_scale)


def fit_brush(format_, width, height, target, limit):
    return (format_ == "PNG" and (width, height) != target and width >= target[0] and width * height <= limit
            and abs(width * target[1] - height * target[0]) <= width + height)


def photo_request(fields):
    if fields.get("seed") == "":
        fields.pop("seed")
    if "series" in fields:
        fields["series"] = json.loads(fields["series"])


def photo_variations(ids, seeds, strengths, now, original, edit):
    rows = []
    for i, ident in enumerate(ids):
        row = dict(id=ident, started=now - i * 0.001, seed=seeds[i], kind="edit" if edit else "generation",
                   strength=strengths[i] if strengths[i] is not None else original)
        if i:
            row.update(state="queued", detail=f"в очереди серии · {i + 1} из {len(ids)}")
        rows.append(row)
    return rows


def photo_step(job, strength, label, seed_supported):
    kind = "upscale" if job.upscale_scale is not None else "brush" if job.mask_media_id else job.kind
    step = image_step(image_id=job.id, kind=kind, model=job.model, prompt=job.prompt, size=job.size, seed=job.seed,
                      strength=strength, created=job.started)
    if job.upscale_scale is not None:
        step["scale"] = job.upscale_scale
    step.update(seed_supported=seed_supported, model_label=label or job.model)
    return step


def photo_result(body):
    data = body.get("data")
    item = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}
    seed = item.get("seed")
    return "url" in item and "b64_json" not in item, item.get("b64_json"), (
        seed if isinstance(seed, int) and not isinstance(seed, bool) else None)


def video_request(fields):
    source_id = fields.pop("source_media_id", None)
    if "prompt" in fields:
        fields["prompt"] = fields["prompt"].replace("\r\n", "\n").replace("\r", "\n")
    return source_id, {k: v for k, v in fields.items() if v != ""}


def video_profile(body, option):
    fixed = option.get("fixed_seconds")
    if fixed is not None and body.seconds != fixed:
        return {"code": "seconds", "message": f"длительность для модели — {fixed} с"}
    if option.get("format") == "video_native":
        body.quality, body.smooth = "native", False
    elif body.quality == "native":
        return {"code": "quality", "message": "для модели не задан нативный профиль видео"}


def video_repeat(row):
    sequence = row["sequence_seconds"]
    return dict(prompt=asked_prompt(row), seconds=5 if sequence else row["seconds"], sequence_seconds=sequence,
                quality=row["quality"], smooth=bool(row["smooth"]), model=row["model"])


def video_arguments(row, seconds):
    if row["video"]:
        arguments = {key: value for key, value in json.loads(row["video"])["arguments"].items() if key != "seed"}
    else:
        arguments = {}
        if seconds is not None:
            arguments["seconds"] = seconds
        if row["requested_model"]:
            arguments["model"] = row["requested_model"]
    if row["prompt"]:
        arguments["prompt"] = row["prompt"]
    return arguments


def video_error(body):
    error = body.get("error")
    text = error.get("message") if isinstance(error, dict) else error
    text = text or body.get("detail")
    return f"ролик не получился: {str(text)[:300]}" if text else "ролик не получился"


def video_download(headers):
    length = headers.get("content-length", "")
    total = int(length) if length.isascii() and length.isdecimal() and len(length) <= 10 else None
    if headers.get("content-encoding", "identity") != "identity" or not total:
        total = None
    return {"received": 0, "total": total}


def video_segment(row):
    assembled = row["assembled_seconds"] + row["seconds"]
    remaining = row["sequence_seconds"] - assembled
    return assembled, remaining, min(5, remaining) or assembled


def video_poll(rows, paused, watching, limit, turns, now):
    for conn_id in [c for c, until in paused.items() if until <= now]:
        del paused[conn_id]
    by_conn = {}
    for row in rows:
        by_conn.setdefault(row["connection_id"], []).append(row)
    order = list(by_conn)
    if order:
        shift = next(turns) % len(order)
        order = order[shift:] + order[:shift]
    return [(key, by_conn[key]) for key in order
            if key not in watching and paused.get(key, 0) <= now][:max(0, limit - len(watching))]


def gallery_page(rows, limit, newer):
    rows = sorted(rows, key=lambda row: (row["created"], row["id"]), reverse=True)
    return rows[-limit:] if newer else rows[:limit]


def photo_current(jobs, user_id, kinds, terminal):
    mine = [j for j in jobs if j.user_id == user_id and j.kind in kinds
            and (j.state not in terminal or (j.state == "done" and j.description is not None))]
    return max(mine, key=lambda j: j.started, default=None)
