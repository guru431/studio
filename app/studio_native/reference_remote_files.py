"""Размеры дерева, навыки и файлы моста."""
import base64
import binascii
import codecs
import re

from .reference_events import project_path
from .reference_workspace import event_time


def folder_stats(data, path, max_path):
    items = data.get("items")
    if not isinstance(items, list) or not items or len(items) > 5000:
        raise ValueError("bridge")
    result = []
    for item in items:
        if (not isinstance(item, dict) or not isinstance(item.get("path"), str)
                or (path and item["path"] != path and not item["path"].startswith(path + "/"))
                or not all(type(item.get(key)) is int and item[key] >= 0 for key in ("size", "files", "folders"))):
            raise ValueError("bridge")
        if not project_path(item["path"], max_path):
            raise ValueError("bridge")
        result.append({key: item[key] for key in ("path", "size", "files", "folders")}
                      | {"complete": item.get("complete") is True})
    if not any(item["path"] == path for item in result):
        raise ValueError("bridge")
    return {"items": result, "complete": data.get("complete") is True and all(item["complete"] for item in result),
            "skipped_links": data.get("skipped_links") if type(data.get("skipped_links")) is int and data["skipped_links"] >= 0 else 0,
            "checked_at": event_time(data.get("checked_at"))}


def folder_skills(data, folders, limit, maximum):
    items = []
    for row in data.get("items") if isinstance(data.get("items"), list) else ():
        if (not isinstance(row, dict) or not isinstance(row.get("name"), str)
                or re.fullmatch(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", row["name"]) is None or row.get("folder") not in folders):
            continue
        description = row.get("description")
        items.append({"name": row["name"], "folder": row["folder"],
                      "description": description[:maximum] if isinstance(description, str) else ""})
    return {"items": items[:limit], "truncated": data.get("truncated") is True or len(items) > limit}


def upload_span(token, header, length):
    span = re.fullmatch(r"bytes (\d{1,10})-(\d{1,10})/(\d{1,10})", header)
    if not re.fullmatch("[a-f0-9]{32}", token) or not span or not length:
        return None
    offset, end, total = map(int, span.groups())
    if end == offset + length - 1 and end < total <= 2 << 30:
        return offset, total


def bridge_bytes(data, limit):
    text = data.get("data")
    if isinstance(text, str) and len(text) > (limit + 2) // 3 * 4:          # не раскодировать заведомо лишнее
        raise OverflowError("size")
    try:
        # ASCII-строка разбирается напрямую, без промежуточной копии Base64 в bytes.
        raw = binascii.a2b_base64(text, strict_mode=True)
    except (TypeError, ValueError):           # не строка, не ASCII, не base64 (binascii.Error — ValueError)
        raise ValueError("bridge") from None
    if len(raw) > limit:
        raise OverflowError("size")
    return raw


class TextPreview:
    def __init__(self, maximum, chunk):
        self.maximum, self.chunk = maximum, chunk
        self.snapshot = self.size = None
        self.offset = 0
        self.decoder = codecs.getincrementaldecoder("utf-8")()

    @property
    def complete(self):
        return self.size == self.offset

    def append(self, part):
        if not all(isinstance(part.get(k), str) for k in ("data", "snapshot")):
            raise ValueError("bridge")
        if self.size is None:
            self.size = part.get("size")
            self.snapshot = part["snapshot"]
            if (type(self.size) is not int or not 0 <= self.size <= self.maximum
                    or not re.fullmatch(r"[0-9a-f]{64}", self.snapshot)):
                raise ValueError("bridge")
        count = min(self.size - self.offset, self.chunk)
        if part.get("size") != self.size or part["snapshot"] != self.snapshot or len(part["data"]) != ((count + 2) // 3) * 4:
            raise ValueError("bridge")
        try:
            chunk = base64.b64decode(part["data"], validate=True)
        except ValueError:
            raise ValueError("bridge") from None
        if len(chunk) != count:
            raise ValueError("bridge")
        if b"\0" in chunk:
            raise ValueError("binary")
        try:
            self.decoder.decode(chunk, final=self.offset + count == self.size)
        except UnicodeDecodeError:
            raise ValueError("binary") from None
        self.offset += count
        return chunk
