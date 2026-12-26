"""Серия, запросы и задания раздела «Фото»."""
from .reference_jobs import series_strengths


def source_chain(media_id, local, external, depth):
    def lookup(mid, seen):
        if mid is None:
            return []
        chain = local(mid)
        if chain is not None:
            return chain
        if mid not in seen and len(seen) < depth:
            photo = external(mid)
            if photo is not None:
                return lookup(photo["source_media_id"], seen | {mid}) + photo["chain"]
        return [{"kind": "upload", "media_id": mid}]

    return lookup(media_id, set())


def visible_chain(chain, live):
    out = []
    for step in chain:
        step = dict(step)
        if "image_id" in step:
            step["gone"] = not live("mcp" if step.get("mcp_job_id") else "image", step["image_id"])
        elif "video_id" in step:
            step["gone"] = not live("video", step["video_id"])
        if "media_id" in step and not (step["media_id"] and live("media", step["media_id"])):
            del step["media_id"]
        out.append(step)
    return out


def photo_expired(jobs, now, keep, text_keep):
    expired, delivered = [], []
    for job in jobs:
        old = job.delivered_at is not None and now - job.delivered_at > text_keep
        if job.finished_at is not None and now - job.finished_at > keep and (job.delivered_at is None or old):
            expired.append(job.id)
        elif old:
            delivered.append(job)
    return expired, delivered


def photo_series(series, strength, edit, kind, option):
    allowed = edit and kind == "srvllm" and "strength" in option.get("capabilities", ())
    count, vary = (series.count, series.vary) if series else (1, "seed")
    strengths = [strength if allowed else None] * count
    if vary == "strength":
        if not allowed:
            raise ValueError("серия по силе — только модели с силой изменения и с исходным фото")
        if series.strength_to is None:
            raise ValueError("для серии по силе нужна сила «до»")
        try:
            strengths = series_strengths(strength, series.strength_to, count)
        except ValueError:
            raise ValueError(f"слишком узкий диапазон для {count} вариантов") from None
    return count, vary, strengths


def photo_slots(models):
    targets = {}
    for model, option in models.items():
        slot = option.get("release_id")
        if slot and option.get("format") != "description":
            targets.setdefault(slot, model)
    return targets


def photo_payload(job, external_sizes):
    option = job.options
    sizes = option.get("image_sizes", {})
    payload = {"model": job.gateway_model, "prompt": job.prompt, "n": 1}
    if external_sizes is None:
        payload["size"] = sizes.get(job.size, job.size)
        payload["response_format"] = "b64_json"
        capabilities = option.get("capabilities")
        if capabilities is None or "seed" in capabilities:
            payload["seed"] = job.seed
        if job.image is not None and "strength" in (capabilities or ()):
            payload["strength"] = job.strength
    else:
        payload["response_format"] = "b64_json"
        sizes = {**external_sizes, **sizes}
        if job.size in sizes:
            payload["size"] = sizes[job.size]
    return {k: str(v) for k, v in payload.items()} if job.image is not None else payload


def photo_description(model, prompt, image, description, translation, tokens):
    if image is None:
        content = translation + prompt
    else:
        content = [{"type": "text", "text": description},
                   {"type": "image_url", "image_url": {"url": "data:image/png;base64," + image.decode("ascii")}}]
        tokens = 4096
    return {"model": model, "messages": [{"role": "user", "content": content}],
            "temperature": 0.2, "max_tokens": tokens, "chat_template_kwargs": {"enable_thinking": False}}


def photo_text(response):
    choices = response.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    message = choice.get("message")
    text = message.get("content") if isinstance(message, dict) else None
    if not isinstance(text, str) or not text.strip():
        return "", False
    return text.strip(), choice.get("finish_reason") == "length"


def photo_text_jobs(jobs, after, titles, states, cancel):
    out = []
    for job in jobs:
        if (job.finished_at or after) < after:
            continue
        item = {"section": "photo", "id": job.id, "kind": job.kind, "title": titles[job.kind],
                "state": "running" if job.finished_at is None else states[job.state], "detail": job.detail,
                "started": job.started, "finished": job.finished_at, "href": "photo"}
        if job.finished_at is None:
            item["cancel"] = cancel.format(job.id)
        out.append(item)
    return out
