"""Цепочки изображений и роликов, включая старые записи без снимка."""
import json


def image_step(*, image_id: str, kind: str, model: str, prompt: str, size: str, seed: int,
               strength: "float | None", created: float) -> dict:
    return {"kind": kind, "image_id": image_id, "model": model, "prompt": prompt, "size": size, "seed": seed,
            "strength": strength, "created": created}


def video_step(*, video_id: str, prompt: str, prompt_source: "str | None", seconds: int, quality: str,
               created: float) -> dict:
    return {"kind": "video", "video_id": video_id, "prompt": prompt, "prompt_source": prompt_source,
            "seconds": seconds, "quality": quality, "created": created}


def _own_image_step(row) -> dict:
    kind = "brush" if row["mask_media_id"] else "edit" if row["source_media_id"] else "generation"
    return image_step(image_id=row["id"], kind=kind, model=row["model"], prompt=row["prompt"], size=row["size"],
                      seed=row["seed"], strength=row["strength"], created=row["created"])


def _finish(chain: list[dict], **last) -> list[dict]:
    """Последний шаг — со значениями строки: картинка и seed приходят после создания."""
    return [*chain[:-1], {**chain[-1], **last}]


def image_chain(row, lookup, limit):
    if row["chain"] is not None:
        return _finish(json.loads(row["chain"]), media_id=row["media_id"], seed=row["seed"])
    # старая строка: назад по ссылкам до сохранённой цепочки, загрузки, круга или limit
    tail, seen, prefix = [], set(), []
    while True:
        tail.append({**_own_image_step(row), "media_id": row["media_id"]})
        seen.add(row["id"])
        source = row["source_media_id"]
        if source is None or len(tail) >= limit:
            break
        parent = lookup(source)
        if parent is None:
            prefix = [{"kind": "upload", "media_id": source}]
            break
        if parent["id"] in seen:
            break
        if parent["chain"] is not None:
            prefix = image_chain(parent, lookup, limit)
            break
        row = parent
    return prefix + tail[::-1]


def video_chain(row, source):
    last = {"media_id": row["media_id"], "prompt": row["prompt"], "prompt_source": row["prompt_source"]}
    if row["chain"] is not None:
        return _finish(json.loads(row["chain"]), **last)
    own = video_step(video_id=row["id"], prompt=row["prompt"], prompt_source=row["prompt_source"],
                     seconds=row["seconds"], quality=row["quality"], created=row["created"])
    return source(row["source_media_id"]) + [{**own, **last}]


def video_counts(rows, parents, lookup, limit):
    counts = {r["id"]: len(json.loads(r["chain"])) for r in rows if r["chain"] is not None}
    legacy = [r for r in rows if r["chain"] is None]
    for row in legacy:
        count, source, seen = 1, row["source_media_id"], set()  # свой шаг ролика
        while source is not None:
            parent = parents.get(source)
            if parent is None:
                count += len(lookup(source))
                break
            if parent["id"] in seen:
                break
            if parent["steps"] is not None:
                count += parent["steps"]
                break
            count += 1
            seen.add(parent["id"])
            if len(seen) >= limit:
                break
            source = parent["source_media_id"]
        counts[row["id"]] = count
    return counts
