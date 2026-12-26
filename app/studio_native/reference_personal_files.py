"""Выдача «Моих файлов» после проверки прав на сервер MCP."""
import re

from .reference_storage import preview_kind, storage_entry, storage_listing, storage_name, storage_size


def personal_entry(reply, name, limit):
    entries = reply.get("entries") if isinstance(reply, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and storage_name(entry.get("name"), limit) == name and entry.get("dir") is not True:
            return storage_entry(entry, name)


def personal_listing(reply, path, limit, maximum, media, text):
    listed = storage_listing(reply, path, limit, maximum)
    for entry in listed["entries"]:
        if not entry["dir"]:
            entry["preview_kind"] = preview_kind(entry["name"], media, text)
    return listed


def personal_servers(rows, chunk, local, sections, found):
    items = [{"sid": sid, "name": name, "max_upload": files["max_upload"],
              "chunk": min(files["chunk"], chunk), "protected": bool(protected)}
             for sid, name, protected, files in rows]
    if local:
        studio = {"sid": 0, "name": "Студия", "local": True}
        if found is not None:
            studio["sections"] = [s for s in sections if s in found]
        items.append(studio)
    return items


def personal_trash(reply, maximum):
    return [{"id": item["id"], "path": item["path"], "deleted": item.get("deleted"), "size": storage_size(item.get("size"))}
            for item in (reply if isinstance(reply, list) else [])[:maximum]
            if isinstance(item, dict) and isinstance(item.get("id"), str) and re.fullmatch("[0-9a-f]{32}", item["id"])
            and isinstance(item.get("path"), str)]


def personal_zip(path, exclude, limit):
    if any(not storage_name(name, limit) or name in (".", "..") for name in exclude):
        raise ValueError("name")
    data = {"path": path, **({"exclude": exclude} if exclude else {})}
    return data, (path.rpartition("/")[2] or "files") + ".zip"


def personal_range(header, chunk):
    if header == "bytes */0":
        return 0, 0
    found = re.fullmatch(r"bytes (\d{1,15})-(\d{1,15})/(\d{1,15})", header)
    if not found:
        raise ValueError("format")
    start, end, total = map(int, found.groups())
    if not start <= end < total:
        raise ValueError("range")
    if end - start + 1 > chunk:
        raise ValueError("limit")
    return end - start + 1, total


def personal_upload(reply):
    reply = reply if isinstance(reply, dict) else {}
    return {"done": reply.get("done") is True, "size": storage_size(reply.get("size"))}


def personal_preview_name(name, force_text, media, text):
    if name.lower().endswith((".srt", ".vtt")) or (force_text and preview_kind(name, media, text) != "text"):
        return name + ".txt"
    return name


def personal_preview_text(kind, text):
    if kind == "svg":
        return '<!doctype html><meta charset="utf-8"><body style="margin:0">' + text
    return text[:60_000] if kind == "text" else text


def personal_link_card(key, sid, server, name, size, created, expires):
    return {"id": key, "sid": sid, "server": server, "name": name or "",
            "size": size, "created": created, "expires": expires}
