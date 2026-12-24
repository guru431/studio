"""Диапазоны HTTP, ограничения плейлистов, страницы результатов и пути медиатеки."""
import re
from pathlib import PurePosixPath

RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")
UNSATISFIABLE = "unsatisfiable"


def byte_range(header: str, size: int) -> "tuple[int, int] | str | None":
    """Один диапазон `bytes=a-b`, `a-` или `-n` → (начало, конец включительно); UNSATISFIABLE — 416
    (начало за концом файла, `-0`, `-n` у пустого файла). None — заголовок не наш одиночный диапазон (несколько диапазонов,
    другая единица, `5-1`, мусор): его не замечают, ответ — файл целиком (RFC 9110 §14.2)."""
    match = RANGE_RE.fullmatch(header.strip())
    if match is None or match.groups() == ("", ""):
        return None
    first, last = match.groups()
    # Unsupported bounds are ignored, like multi-range requests. Keep integer parsing bounded
    # even when the header fits the HTTP server's limit but exceeds Python's digit limit.
    if len(first) > 20 or len(last) > 20:
        return None
    if first == "":
        if int(last) == 0 or size == 0:          # у пустого файла нет ни байта: (0, -1) — не диапазон
            return UNSATISFIABLE
        return max(0, size - int(last)), size - 1
    start, end = int(first), int(last) if last else size - 1
    if last and end < start:
        return None
    if start >= size:
        return UNSATISFIABLE
    return start, min(end, size - 1)


def job_metadata(job):
    metadata = {k: job[k] for k in ("owner", "kind", "proxy_sealed") if k in job}
    metadata["edit"] = {k: bool((job.get("edit") or {}).get(k)) for k in ("asr", "remote")}
    download = job.get("download") or {}
    metadata["download"] = {"proxy": download.get("proxy"), "fallback_routes": bool(download.get("fallback_routes"))}
    return metadata


def download_view(ident, job, info, active, cancelled, details):
    result = {"id": ident, "kind": job["kind"], "created": job["created"],
              "destination": job.get("destination", ""),
              **{key: info[key] for key in ("state", "progress", "file_progress", "reason", "retry", "disk_free") if key in info}}
    if result.get("state") in active and cancelled:
        result["state"] = "stopping"
    if info.get("transfers"):
        result["name"] = info["transfers"][-1]["name"]
    if details:
        result["command"] = info.get("command", "")
        result["transfers"] = info.get("transfers", [])
        if job["kind"] == "download" and info.get("state") in active:
            urls = (job.get("download") or {}).get("urls", [])
            result["waiting"] = max(0, len(urls) - info.get("item", 0) - bool(result["transfers"]))
    return result


def download_page(result, info, files, assets, entries, offset, changes, transcribe_type):
    result["files"] = files[offset:offset + 100]
    if assets is not None:
        result["assets"] = [key if key in entries else None for key in assets[offset:offset + 100]]
    result["offset"] = offset
    result["changes"] = changes[offset:offset + 100]
    # Как при скачивании архива, без явной отметки inherited файл входит в результат.
    inherited = changes[:len(files)].count("inherited")
    if inherited:
        result["changed_count"] = len(files) - inherited
    result["transcribable"] = [i for i, name in enumerate(result["files"], offset) if transcribe_type(name)]
    result["file_count"] = len(files)
    result["archive"] = bool(info.get("archive"))


def _seconds(value):
    hours, minutes, seconds = map(float, value.split("-"))
    return hours * 3600 + minutes * 60 + seconds


def download_limit(download, confirmed, maximum, clip, amount, seconds):
    if not download or download.get("metadata_only"):
        return
    urls = download["urls"]
    count = len(urls)
    unbounded = False
    if download.get("playlist_items"):
        items = [list(map(int, item.split("-"))) for item in download["playlist_items"].split(",")]
        count *= sum(pair[-1]-pair[0]+1 for pair in items)
    elif download.get("playlist_end"):
        count *= download["playlist_end"] - (download.get("playlist_start") or 1) + 1
    elif (download.get("full_playlist") or download.get("playlist_start")
          or any("/playlist" in url or "list=" in url for url in urls)):
        unbounded = True
    if maximum and (count > maximum or unbounded):
        return "playlist"
    duration = None
    if download.get("trim_end"):
        duration = _seconds(download["trim_end"]) - _seconds(download.get("trim_start") or "00-00-00")
    if clip and (duration is None or duration > clip):
        return "clip"
    if not confirmed and ((amount and (unbounded or count >= amount)) or
                          (seconds and (duration is None or duration >= seconds))):
        return "media_confirm"


def library_move(entries, batch, parent, prefix, old):
    result = {}
    if parent in batch:
        raise ValueError()
    paths = {item["path"] for key, item in entries.items() if key not in batch}
    for key, item in batch.items():
        new = prefix + item["path"].removeprefix(old + "/" if old else "")
        if new in paths or len(PurePosixPath(new).parts) > 32:
            raise ValueError()
        result[key] = new
    return result
