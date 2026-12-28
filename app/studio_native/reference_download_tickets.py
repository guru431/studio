"""Эталон проверки билетов, заголовков и диапазонов файлов."""
import re

from .reference_media_inventory import media_range
from .reference_url_fields import url64


def personal_ticket(fields, uid, sid, now, ttl):
    if not isinstance(fields, list) or len(fields) != 6:
        raise ValueError("ticket")
    owner, server, stamp, kind, issued, value = fields
    if owner != uid or server != sid or kind not in ("file", "zip", "preview") or not 0 <= now - issued <= ttl:
        raise ValueError("ticket")
    return stamp, kind, value


def section_ticket(fields, uid, section, kind, now, ttl):
    if not isinstance(fields, list) or len(fields) < 6:
        raise ValueError("ticket")
    owner, sid, stamp, scope, purpose, issued, *payload = fields
    if owner != uid or scope != section or purpose != kind or not 0 <= now - issued <= ttl:
        raise ValueError("ticket")
    return sid, stamp, payload


def personal_cookie(fields, scope, now, ttl):
    if not isinstance(fields, list) or len(fields) < 3:
        raise ValueError("ticket")
    tag, lid, issued, *selection = fields
    if (tag != scope or not isinstance(lid, str) or not re.fullmatch(r"[0-9a-f]{32}", lid)
            or not 0 <= now - issued < ttl):
        raise ValueError("ticket")
    return lid, issued, selection


def personal_download(kind, value):
    if kind == "file" and isinstance(value, str):
        return "/files/content", {"X-Studio-Path": url64(value.encode())}, value.rpartition("/")[2]
    if kind == "zip" and isinstance(value, list) and len(value) == 2 and re.fullmatch(r"[0-9a-f]{32}", str(value[0])):
        return f"/files/zip/{value[0]}", {}, str(value[1])


def personal_upload_headers(path, header, headers):
    out = {"X-Studio-Path": url64(path.encode()), "Content-Range": header}
    for name in ("X-Studio-Upload-Id", "X-Studio-Upload-Checksum"):
        if value := headers.get(name):
            out[name] = value
    return out


def mcp_stream_headers(status, headers, maximum):
    outgoing = {key: headers[key] for key in ("content-length", "content-range", "accept-ranges") if key in headers}
    if status == 416:
        return {k: v for k, v in outgoing.items() if k != "content-length"}
    if status not in (200, 206) or headers.get("content-encoding", "identity") != "identity":
        return None
    length = outgoing.get("content-length", "")
    if maximum is None:
        if length and not re.fullmatch(r"[0-9]{1,15}", length):
            return None
        outgoing.update({"Cache-Control": "private, no-store", "Content-Security-Policy": "default-src 'none'; sandbox"})
    else:
        if length and (not re.fullmatch(r"[0-9]{1,10}", length) or int(length) > maximum):
            return None
        outgoing["Content-Security-Policy"] = "sandbox; default-src 'none'"
    outgoing["X-Content-Type-Options"] = "nosniff"
    return outgoing


def personal_link_range(header, size, base, disposition):
    status, start, length, extra = media_range(header, size)
    if status == 200 and header:
        status, start, length, extra = 416, 0, 0, {"Content-Range": f"bytes */{size}"}
    headers = {**base, "Accept-Ranges": "bytes", "X-Content-Type-Options": "nosniff",
               "Content-Disposition": disposition, "Content-Security-Policy": "default-src 'none'; sandbox"}
    return status, start, length, headers | extra


def snapshot_evictions(cache, incoming, max_entries, max_bytes):
    current = dict(cache)
    removed = []
    while current and (len(current) >= max_entries or incoming + sum(v[1] for v in current.values()) > max_bytes):
        removed.append(next(iter(current)))
        del current[removed[-1]]
    return removed


def personal_preview_lookup(cache, key, now):
    for expired in [item for item, (until, _) in cache.items() if until <= now]:
        del cache[expired]
    kept = cache.get(key)
    return kept[1] if kept is not None else None


def personal_preview_store(cache, key, expires, value, maximum):
    while cache and len(cache) >= maximum:
        del cache[next(iter(cache))]
    cache[key] = (expires, value)
