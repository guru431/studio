"""Отбор из доступных пользователю файлов и неотправленных сообщений."""
from fnmatch import fnmatchcase
import re

SURROGATE = re.compile(r"[\ud800-\udfff]")


def unsent_messages(items, user_id):
    if not isinstance(items, list):
        return []
    return [{"id": item["id"], "text": item["text"],
             **({"input_text": item["input_text"], "version": item["version"]}
                if type(item.get("version")) is int and isinstance(item.get("input_text"), str)
                and not SURROGATE.search(item["input_text"]) else {}),
             **({"uncertain": True} if item.get("uncertain") is True else {}),
             **({"attachments": item["attachments"]} if type(item.get("attachments")) is int
                and 0 < item["attachments"] <= 200 else {})} for item in items[:200]
            if isinstance(item, dict) and item.get("actor", user_id) == user_id
            and isinstance(item.get("id"), str) and re.fullmatch(r"[0-9a-f]{16}", item["id"])
            and isinstance(item.get("text"), str) and not SURROGATE.search(item["text"])]


def selected_files(entries, paths, maximum):
    if not isinstance(paths, list) or not 1 <= len(paths) <= 300 or not all(isinstance(p, str) and p for p in paths):
        raise ValueError()
    result = {}
    seen = set()
    size = 0
    for name, row in entries:
        matches = {p for p in paths if name == p or name.startswith(p.rstrip("/") + "/")}
        if matches:
            seen.update(matches)
            size += row["size"]
            if size > maximum or len(result) >= 300:
                raise ValueError()
            result[name] = row["media_id"]
    if seen != set(paths):
        raise ValueError()
    return result


def project_listing(entries, mask, path):
    if not isinstance(mask, str) or len(mask) > 180:
        raise ValueError()
    rows = []
    for name, row in entries:
        if (not path or name.startswith(path + "/")) and fnmatchcase(row["name"].casefold(), mask.casefold()):
            rows.append({"path": name, "size": row["size"]})
            if len(rows) == 300:
                break
    return rows
