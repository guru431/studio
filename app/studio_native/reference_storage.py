"""Каталоги хранилища MCP и локальной истории."""
import json
from urllib.parse import quote


def storage_path(value, root, limit):
    """Путь от личной папки через `/`: без `..`, `\\` и управляющих; пустой — сама папка (только `root`)."""
    if not isinstance(value, str) or len(value) > limit or "\\" in value or not value.isprintable():
        raise ValueError("path")
    parts = [part for part in value.split("/") if part not in ("", ".")]
    if ".." in parts or (not parts and not root):
        raise ValueError("path")
    return "/".join(parts)


def storage_name(value, limit):
    return value if isinstance(value, str) and 0 < len(value) <= limit and value.isprintable() and "/" not in value \
        else None


def storage_size(value):
    return value if type(value) is int and value >= 0 else 0


def file_timestamp(value):
    """Unix seconds in the range supported by the browser's Date."""
    return value if type(value) in (int, float) and -8_640_000_000_000 <= value <= 8_640_000_000_000 else None


def storage_entry(entry, name):
    mtime = file_timestamp(entry.get("mtime"))
    created = file_timestamp(entry.get("created"))
    folder = entry.get("dir") is True
    counts = {key: entry[key] for key in ("files", "folders")
              if folder and type(entry.get(key)) is int and entry[key] >= 0}
    return {"name": name, "dir": folder, "size": storage_size(entry.get("size")),
            "mtime": mtime if mtime is not None and mtime >= 0 else None,
            **({"expires_at": file_timestamp(entry["expires_at"])} if "expires_at" in entry and not folder else {}),
            **({"created": created} if created is not None else {}), **counts}


def storage_listing(reply, path, limit, maximum):
    reply = reply if isinstance(reply, dict) else {}
    entries = []
    for entry in reply.get("entries") if isinstance(reply.get("entries"), list) else []:
        name = storage_name(entry.get("name"), limit) if isinstance(entry, dict) else None
        if name is None:
            continue
        entries.append(storage_entry(entry, name))
        if len(entries) >= maximum:
            break
    return {"path": path, "total_bytes": storage_size(reply.get("total_bytes")), "entries": entries,
            **({"zip_exclude": True} if reply.get("zip_exclude") is True else {})}


def preview_kind(path, media, text):
    _, dot, ext = path.rpartition("/")[2].rpartition(".")
    suffix = dot + ext.lower() if dot else "."
    if suffix in media:
        return media[suffix]
    if suffix == ".pdf":
        return "pdf"
    return "text" if suffix in text else ""


def local_kind(name, mime, media, text) -> str:
    kind = mime if mime in media.values() else preview_kind(name, media, text)
    return kind if kind in ("pdf", "text") or kind == mime else ""


def stored_preview_kind(name, mime, media, text) -> str:
    if mime in ("text/plain", "text/html", "image/svg+xml", "application/octet-stream"):
        if name.lower().endswith((".html", ".htm")):
            return "html"
        if name.lower().endswith(".svg"):
            return "svg"
    return local_kind(name, mime, media, text) or ("text" if mime == "text/plain" else "")


def local_files(rows, route, maximum, speech_title, media, text):
    entries = []
    for row in rows[:maximum]:
        source = f"/api/media/{row['id']}"
        name = row["download_name"]
        title = row["title"]
        if title and row["section"] == "speech":
            prefix = " ".join(title[:speech_title].split())
            title = prefix + "…" if prefix and len(title) > speech_title else prefix
        kind = local_kind(name, row["mime"], media, text)
        url = f"/api/my-files/0/preview/{row['id']}" if kind in ("pdf", "text") else source
        delete_urls = [f"/api/{route}/{quote(record_id, safe='')}" for record_id in json.loads(row["delete_ids"])] if route else []
        entries.append({"id": row["id"], "name": name, "dir": False, "size": row["size"], "section": row["section"],
                        "created": row["created"], "mtime": row["created"],
                        **({"title": title} if title else {}),
                        **({"protected": True} if row["protected"] else {}),
                        **({"delete_urls": delete_urls} if delete_urls else {}),
                        "download": source + "?download=1", "preview": {"url": url, "kind": kind} if kind else None})
    return {"path": "", "entries": entries, "next": rows[maximum - 1]["id"] if len(rows) > maximum else None}
