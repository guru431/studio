"""Пути, архив уже загруженных файлов и резерв для медиазаданий."""
from pathlib import PurePosixPath
import posixpath
import re


def library_path(name):
    parts = name.split("/")
    return len(name) <= 480 and len(parts) <= 12 and not any(
        not part or part.startswith(".") or len(part.encode("utf-8", "replace")) > 190
        or re.search(r'[\x00-\x1f\x7f\\:*?"<>|\ud800-\udfff]', part) for part in parts)


def media_targets(paths, edit, audio):
    names = [PurePosixPath(s) for s in paths]
    if any(name.is_absolute() or ".." in name.parts or "\\" in str(name) for name in names):
        raise ValueError("Invalid library path")
    common = PurePosixPath(posixpath.commonpath([name.parent.as_posix() for name in names])) if paths else None
    tracks = edit.get("operation") in {"mix", "replace", "add", "mux_subs", "burn_subs"}
    targets = []
    for i, name in enumerate(names):
        target = f"{1 if audio else i}-{name.name}" if tracks else name.relative_to(common).as_posix()
        if edit.get("operation") == "join":
            index = edit["library_positions"][i] if edit.get("library_positions") else i
            target = f"{index:02}-{name.name}"
        targets.append(target)
    return targets


def download_profile(job):
    return {k: v for k, v in (job.get("download") or {}).items() if k not in {
        "reuse", "fallback_routes", "proxy", "cookies", "saved_cookies"}}


def download_records(rows):
    contents = {}
    for index, archive in rows:
        contents.setdefault(index, set()).add(archive)
    return {i: "\n".join(sorted(records)) + "\n" for i, records in contents.items()}


def media_reserve(active, upload, cookies, reserve):
    inputs = working = 0
    for phase, size in active:
        if phase == "edit":
            inputs += max(0, 2 * upload - size)
        elif phase == "cookies":
            inputs += 2*cookies
        elif phase == "running":
            working = size
    return inputs + max(0, reserve-working)


def archive_limit(raw, ceiling):
    return int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 11 and 0 < int(raw) <= ceiling else ceiling
