"""Эталон операций над доступной частью дерева проекта."""
from pathlib import PurePosixPath
import re

_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f]')
_RESERVED = re.compile(r"(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)", re.IGNORECASE)


def project_name(raw, limit, source):
    if source:
        name = _UNSAFE.sub("_", raw).strip(" .")[:limit].rstrip(" .") or "file"
        return "_" + name[:limit - 1] if _RESERVED.match(name) else name
    name = raw.strip()
    if name and len(name) <= limit and not name.endswith(".") and not _UNSAFE.search(name) and not _RESERVED.match(name):
        return name


def available_project_name(name, names, limit):
    stem, dot, extension = name.rpartition(".")
    if not stem or len(extension) > 24:
        stem, dot, extension = name, "", ""
    for index in range(2, len(names) + 2):
        suffix = f" ({index}){dot}{extension}"
        candidate = stem[:limit - len(suffix)] + suffix
        if candidate.casefold() not in names:
            return candidate


def project_import(files, root, children, depth, limit, maximum):
    existing = {}
    planned = {}
    results = []
    for path, size in files:
        names = [project_name(part, limit, False) for part in path.split("/")]
        if not all(names) or len(names) - 1 > depth:
            results.append("invalid")
            continue
        if size > maximum:
            results.append("too_large")
            continue
        parts = [name.casefold() for name in names]
        parent = root
        stored = True
        issue = None
        for index, name in enumerate(parts):
            final = index == len(parts) - 1
            key = tuple(parts[:index + 1])
            if stored and parent not in existing:
                existing[parent] = {row["name_key"]: row for row in children(parent)}
            row = existing[parent].get(name) if stored else None
            if row is not None and (final or row["media_id"] is not None):
                issue = "exists"
                break
            if key in planned and (final or planned[key]):
                issue = "exists"
                break
            stored = row is not None
            parent = row["id"] if stored else None
        if issue is None:
            for index in range(len(parts)):
                planned[tuple(parts[:index + 1])] = index == len(parts) - 1
        results.append(issue)
    return results


def project_preview(rows, names):
    children = {}
    entries = []
    for row in rows:
        children.setdefault(row["parent_id"], []).append(row)

    def visit(parent=None, prefix=""):
        for row in children.get(parent, ()):
            name = prefix + row["name"]
            if row["media_id"] is None:
                entries.append({"path": name + "/", "dir": True})
                visit(row["id"], name + "/")
            else:
                entries.append({"path": name, "dir": False})

    visit()
    entries.extend({"path": name, "dir": False, "from_chat": True} for name in names)
    return entries


def project_totals(folders, rows, hidden):
    totals = {folder: {"size": 0, "files": 0, "folders": 0} for folder in folders}
    for row in rows:
        total = totals.get(row["folder"])
        if total is None:
            continue
        mid = row["media_id"]
        if mid is None:
            total["folders"] += 1
        elif row["size"] is not None and (row["user_id"], mid) not in hidden:
            total["files"] += 1
            total["size"] += row["size"]
    return totals


def project_index(rows, maximum, extensions):
    counters = dict(pending=0, failed=0, unsupported=0, empty=0)
    for row in rows:
        if row[3] > maximum or PurePosixPath(row[1].lower()).suffix not in extensions:
            counters["unsupported"] += 1
        elif row[4] is None and row[3]:
            counters["failed" if row[6] else "pending"] += 1
        elif row[5] or not row[3]:
            counters["empty"] += 1
    return counters


def project_reparent(rows, owner):
    by_id = {row["id"]: row for row in rows}
    updates = []
    for row in rows:
        parent = by_id.get(row["parent_id"])
        if row["user_id"] == owner or parent is None or parent["user_id"] != owner:
            continue
        while parent is not None and parent["user_id"] == owner:
            parent = by_id.get(parent["parent_id"])
        updates.append((row, parent["id"] if parent is not None else None))
    return updates
