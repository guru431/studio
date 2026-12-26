"""Эталон объединения ответов REST и событий сокета Open WebUI."""
import json
import re

from . import reference_owui as owui


def owui_version(version, minimum):
    found = re.match(r"(\d+)\.(\d+)", version)
    return found is not None and (int(found[1]), int(found[2])) >= minimum


def owui_account(row, who, cert):
    reenter = "owui_user_id" not in who
    return {"id": row["id"], "label": row["label"], "url": row["base_url"],
            "who": {"name": who.get("name"), "email": who.get("email")},
            "state": "relogin" if reenter else row["state"], "reenter": reenter, "version": row["version"],
            "cert": cert}


def owui_lists(rows, folders):
    convert = owui.folder_item if folders else owui.chat_item
    return [convert(row) for row in rows]


def owui_catalog(rows, lang):
    found = [item for raw in rows if (item := owui.model_item(raw, lang))]
    known = {item["id"] for item in found}
    return found, known, bool(lang and any(item["suggestions"] is None for item in found))


def owui_options(listed, settings, model):
    ui = settings.get("ui") if isinstance(settings.get("ui"), dict) else {}
    raw = next((m for m in listed if isinstance(m, dict) and m.get("id") == model), None) \
        if isinstance(listed, list) else None
    if raw is None or model.startswith("agent:"):
        return None
    info = raw.get("info") if isinstance(raw.get("info"), dict) else {}
    meta = info.get("meta") if isinstance(info.get("meta"), dict) else {}
    return meta, ui


def owui_attachment(body, file_id):
    meta = body.get("meta") if isinstance(body.get("meta"), dict) else {}
    name = meta.get("name") or body.get("filename") or file_id
    return {"type": "file", "id": file_id, "url": file_id, "name": name if isinstance(name, str) else file_id,
            "collection_name": meta.get("collection_name") or body.get("collection_name") or "",
            "status": "uploaded", "size": meta.get("size"), "error": "", "content_type": meta.get("content_type")}


def owui_answers(questions, submitted):
    by_id = {q["id"]: q for q in questions}
    answers = {}
    for key, answer in submitted.items():
        question = by_id.get(key)
        if not question:
            return None
        if answer["type"] == "option":
            index = answer["option_index"]
            if type(index) is not int or not 0 <= index < len(question["options"]):
                return None
            answers[key] = {"type": "option", "option_index": index, **question["options"][index]}
        elif answer["type"] == "other" and question["allow_other"]:
            answers[key] = {"type": "other", "text": answer["text"]}
        else:
            return None
    return answers if answers and answers.keys() == by_id.keys() else None


def owui_snapshot(view):
    messages = []
    for m in view["messages"]:
        if m["role"] not in ("user", "assistant"):
            continue
        messages.append({"role": m["role"], "text": m["text"], "attachments": [],
                         "files": [f["name"] for f in m["files"] if f["name"]],
                         "steps": [{"name": t["name"], "text": t["result"] or ""} for t in m["tools"]],
                         "reasoning": None, "status": "done" if m["done"] else "streaming", "tools": [],
                         "error": m["error"], "todo": None})
    return {"title": view["title"], "messages": messages}


def owui_silence(opening, low, high, default):
    try:
        info = json.loads(opening)
        times = info["pingInterval"], info["pingTimeout"]
        if not all(type(ms) in (int, float) and 0 < ms <= high * 1000 for ms in times):
            return default
        return min(high, max(low, sum(times) / 1000))
    except (ValueError, KeyError, TypeError):
        return default


def owui_frame(body):
    if body.startswith("/"):
        namespace, _, body = body.partition(",")
        if namespace != "/":
            return "", []
    digits = len(body) - len(body.lstrip("0123456789"))
    if digits:
        return body[:digits], []
    try:
        args = json.loads(body)
    except ValueError:
        return "", []
    if not isinstance(args, list) or len(args) < 2 or args[0] != "events":
        return "", []
    return "", owui.normalize(args[1])


def owui_release(event, turns):
    kind = event["type"]
    if kind in ("done", "pending") and event.get("message_id") in turns:
        return [event["message_id"]], False, "ask" if kind == "pending" else "done"
    if kind == "active" and not event["active"]:
        return [m for m, chat in turns.items() if chat == event["chat_id"]], "" in turns.values(), None
    return None
