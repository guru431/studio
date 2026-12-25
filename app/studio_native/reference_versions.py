"""Перечень файлов, версии и выбор пары для сравнения."""
import json
import re

SUFFIXED_VERSION = re.compile(r" \((?:[2-9]|[1-9][0-9]+)\)(?=\.[^.]+$|$)")


def _url(media_id: str, mime: str) -> str:
    """Картинку страница открывает окном — ссылка без скачивания; остальное — скачать с именем файла."""
    return f"/api/media/{media_id}" + ("" if mime.startswith("image/") else "?download=1")


def dialog_files(attachments, media, chat_id, messages, resolve):
    items = [{"kind": kind, "name": item["name"], "size": item["size"], "mime": item["mime"],
              "url": _url(item["media_id"], item["mime"])}
             for kind, rows in (("attachment", attachments), ("media", media)) for item in rows]
    for message in messages:
        for i, step in enumerate(json.loads(message["tools"] or "[]")):
            if not isinstance(step, dict):
                continue
            found = resolve(step)
            for n, entry in enumerate(found if isinstance(found, list) else []):
                if isinstance(entry, dict):
                    items.append({"kind": "result", "name": entry.get("name", ""), "size": None,
                                  "mime": entry.get("mime", ""),
                                  "url": f"/api/chats/{chat_id}/messages/{message['id']}/files/{i}/{n}"})
    return items


def session_versions(recent, messages, limit):
    events = [dict(item) for item in reversed(recent[:limit])]
    for msg in messages:
        for step in json.loads(msg["tools"] or "[]"):
            for item in (step.get("files") or ()) if isinstance(step, dict) else ():
                if isinstance(item, dict) and item.get("local_media") and item.get("name"):
                    events.append({"name": item["name"], "artifact_name": item["name"], "mid": item["local_media"],
                                   "mime": item.get("mime", ""), "created": msg["created"], "order_id": msg["rowid"], "message_id": msg["id"]})
    grouped = {}
    for item in sorted(events, key=lambda event: (event["created"], event["order_id"]))[-limit:]:
        name = item["artifact_name"] or item["name"]
        base = SUFFIXED_VERSION.sub("", name)
        if not item["artifact_name"] and base.casefold() in grouped:
            name = base
        group = grouped.setdefault(name.casefold(), {"name": name, "versions": []})
        if not any(version["mid"] == item["mid"] for version in group["versions"]):
            group["versions"].append(item)
    return list(grouped.values()), len(recent) > limit or len(events) > limit


def version_list(groups, truncated):
    return {"items": [{"name": group["name"], "media_id": group["versions"][-1]["mid"],
                       "versions": len(group["versions"])} for group in groups], "truncated": truncated}


def version_pair(groups, mid, before, after):
    group = next((group for group in groups if group["versions"][-1]["mid"] == mid), None)
    if group is None:
        return None
    versions = group["versions"]
    lookup = {item["mid"]: item for item in versions}
    if (before is not None and before not in lookup) or (after is not None and after not in lookup):
        return None
    pair = [lookup[before]] if before is not None else versions[-2:-1]
    pair.append(lookup[after] if after is not None else versions[-1])
    revisions = [{"media_id": item["mid"], "message_id": item["message_id"], "created": item["created"]}
                 for item in versions]
    if not all(item["mime"].startswith("text/") or item["mime"] in ("application/json", "image/svg+xml") for item in pair):
        pair = []
    return group["name"], revisions, pair
