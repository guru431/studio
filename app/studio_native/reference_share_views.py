"""Эталон состава снимка, предварительного сравнения и видимых ссылок переписки."""
import json
from itertools import zip_longest

from .reference_binary import base64_text
from .reference_chat import result_links, web_links
from .reference_publication import share_inventory


def conversation_links(messages, documents):
    known = {}
    for row in messages:
        if row["role"] == "user":
            known |= web_links(row["content"] or "", None)
        for step in json.loads(row["tools"] or "[]"):
            known |= result_links(step.get("results") or [])
    for row in documents:
        known |= web_links(row["text"] or "", None)
    return known


def share_card(row, url, published):
    return {"enabled": True, "url": url, "published": published, "created": row["created"], "expires": row["expires"],
            "views": row["views"], "viewed": row["viewed"], "fails": row["fails"]}


def share_encoded(snapshot, maximum, count):
    raw = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    if len(raw.encode("utf-8")) <= maximum and len(snapshot["messages"]) <= count:
        return raw


def share_comparison(previous, snapshot, version, transcript):
    preview = {"published": share_inventory(previous), "proposed": share_inventory(snapshot), "version": version}
    if transcript:
        old = previous["item"]["segments"]
        new = snapshot["item"]["segments"]
        preview["changes"] = [{"before": a, "after": b} for a, b in zip_longest(old, new) if a != b]
    return preview


def share_history_page(data, before, size, count):
    items, start = data.get("items"), data.get("start")
    if not isinstance(items, list) or type(start) is not int or start < 0 or (before is not None and start >= before):
        return None
    return items, start, size + len(json.dumps(items, ensure_ascii=True)), count + len(items)


def share_history_image(image, raw, mime, size, maximum):
    encoded = base64_text(raw)
    if size + len(encoded) + 64 > maximum:
        return size
    image.pop("missing")
    image.update(mime=mime, data=encoded)
    return size + len(encoded) + 64


def shared_speech(rows, terminal, uid, media):
    if any(row["state"] not in terminal for row in rows):
        return None
    return [{"text": r["text"], "voice": r["voice_name"] or r["voice"], "duration": r["duration"], "file": shown}
            for r in rows if r["state"] == "done" and (shown := media(uid, r["media_id"]))]


def shared_item(item, title, placeholder, extra):
    files = [item["file"]["file"]] if "file" in item else [r["file"]["file"] for r in item.get("records", ())]
    if extra:
        item["attachments"] = [extra]
        files.append(extra["file"])
    return {"title": title, "messages": placeholder["messages"], "item": item}, files
