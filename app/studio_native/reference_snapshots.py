"""Разрешённые поля снимков чата и агента."""
from .reference_dialogs import human_text
from .reference_remote import timeline_parts


def shared_changes(value) -> list:
    """Правки шага для диффа на странице ссылки: только путь и тексты правки, как их отдал мост."""
    return [{key: change[key] for key in ("path", "patch", "before", "after") if isinstance(change.get(key), str)}
            | ({"truncated": True} if change.get("truncated") is True else {})
            for change in (value if isinstance(value, list) else []) if isinstance(change, dict)
            and isinstance(change.get("path"), str)]


def agent_messages(pages):
    messages, wanted = [], []
    for page in reversed(pages):
        for item in page:
            if not isinstance(item, dict) or item.get("role") not in ("user", "assistant"):
                continue
            # Explicit fields: never publish project paths, machine/session metadata or live controls.
            text = item.get("text") if isinstance(item.get("text"), str) else ""
            steps = [step for step in (item["steps"] if isinstance(item.get("steps"), list) else [])
                     if isinstance(step, dict)]
            message = {"role": item["role"], "text": text,
                       "steps": [{key: step[key] for key in ("name", "tool", "input", "text", "error") if key in step}
                                 | ({"changes": changes} if not step.get("error") and (changes := shared_changes(step.get("changes")))
                                    else {}) for step in steps], "images": []}
            for image in (item["images"] if isinstance(item.get("images"), list) else []):
                if not isinstance(image, dict):
                    continue
                kept = {key: image[key] for key in ("mime", "name", "data") if key in image}
                if "data" not in kept:
                    # Картинка истории — ссылкой {index, name} (протокол §2.2): байты дочитываются ниже или её нет.
                    kept = {**({"name": image["name"]} if isinstance(image.get("name"), str) else {}), "missing": True}
                    if isinstance(item.get("id"), str) and type(image.get("index")) is int and image["index"] >= 0:
                        wanted.append((kept, item["id"], image["index"]))
                message["images"].append(kept)
            if (parts := timeline_parts(item, text, steps)) is not None:
                message["parts"] = parts
            messages.append(message)
    return messages, wanted


def shared_message(message, shown, attachments, reasoning):
    steps = []
    for step in shown["tools"]:
        if step.get("kind") == "knowledge" and isinstance(step.get("hits"), list):
            step = dict(step, hits=[{"doc": hit["doc"], "n": hit["n"]} for hit in step["hits"]
                                   if isinstance(hit, dict) and isinstance(hit.get("doc"), str) and type(hit.get("n")) is int])
        steps.append(step)
    return {"role": message["role"], "text": human_text(message) if shown["skill"] else shown["content"],
            "attachments": [{"file": a["media_id"], "name": a["name"], "kind": a["kind"]} for a in attachments],
            "reasoning": shown["reasoning"] if reasoning else None, "status": message["status"],
            "tools": steps, "error": shown["error"], "todo": shown["todo"],
            "skill": shown["skill"]["name"] if shown["skill"] else None}


def shared_segments(segments):
    return [{key: s[key] for key in ("start", "end", "speaker", "text")} | ({"system": True} if s.get("system") else {})
            for s in segments]


def shared_translation(row, original, text):
    return {"source": original, "text": text, "source_lang": row["detected_lang"] or row["source_lang"],
            "target_lang": row["result_lang"] or row["target_lang"], "markdown": row["scan_id"] is not None}


def original_translation(rows):
    parts = [x for p in rows for x in (p["source"] or "", p["sep"])]
    return "".join(parts[:-1])


def shared_pages(pages):
    return [{"n": p["n"], "state": p["state"], "text": p["text"]} for p in pages]
