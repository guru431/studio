"""Отбор объектов хранилища и параметры выдачи медиа."""
from pathlib import PurePosixPath, PureWindowsPath
import re

from .reference_downloads import byte_range
from .reference_media_index import media_disposition


def media_usage(rows, kinds):
    found = {r["kind"]: (r["files"], r["bytes"]) for r in rows}
    cards = [{"kind": k, "files": found.get(k, (0, 0))[0], "bytes": found.get(k, (0, 0))[1]} for k in kinds]
    return {"kinds": cards, "total": {"files": sum(k["files"] for k in cards), "bytes": sum(k["bytes"] for k in cards)}}


def media_unknown(columns, references, exceptions):
    known = {(table, col) for table, names in references.items() for col in names} | exceptions
    return sorted(f"{table}.{col}" for table, col in columns if (table, col) not in known)


def media_pending(rows, saving):
    return [(r["media_id"], r["rel_path"]) for r in rows if r["media_id"] not in saving]


def media_purged(rows, failed):
    missed = {mid for mid, _ in failed}
    return [(mid,) for mid, _ in rows if mid not in missed], [(mid,) for mid in missed]


def media_archive_rows(rows, ids):
    found = {row["id"]: row for row in rows}
    return [found[key] for key in ids if key in found]


def media_headers(row, filename, download, cache):
    headers = {"Accept-Ranges": "bytes", "Cache-Control": cache, "X-Content-Type-Options": "nosniff"}
    if download or filename is not None:
        headers["Content-Disposition"] = media_disposition(filename or row["download_name"])
    return headers


def media_range(spec, size):
    span = None if spec is None else byte_range(spec, size)
    if span is None:
        return 200, 0, size, {"Content-Length": str(size)}
    if span == "unsatisfiable":
        return 416, 0, 0, {"Content-Range": f"bytes */{size}"}
    start, end = span
    return 206, start, end - start + 1, {"Content-Range": f"bytes {start}-{end}/{size}",
                                      "Content-Length": str(end - start + 1)}


def media_result_name(name):
    if not isinstance(name, str) or not name or "\\" in name or PureWindowsPath(name).drive:
        raise ValueError("invalid result name")
    if any(part in {"", ".", ".."} for part in name.split("/")) or "\x00" in name:
        raise ValueError("invalid result name")
    return name


def library_unclaimed(entries, names):
    return [key for key in names if isinstance(key, str) and re.fullmatch(r"[0-9a-f]{32}", key) and key not in entries]


def library_previous(entries):
    return {key for key, row in entries.items() if row["size"] is not None}


def library_legacy(entries, prefix):
    return [(key, item) for key, item in entries.items()
            if item["size"] is not None and "modified" not in item and item["path"].startswith(prefix)]


def library_plan(names, prepared, destination, changes, previous):
    files = []
    for index, name in enumerate(names):
        if index not in prepared:
            files.append(None)
            continue
        size, modified = prepared[index]
        prior = previous.get(name) if index < len(changes) and changes[index] == "inherited" else None
        files.append((PurePosixPath(destination, name), size, modified, prior))
    return files


def library_downloaded(names, ids, downloads):
    return [[*downloads[name], key] for name, key in zip(names, ids) if name in downloads]
