"""Эталон состояния сокета, событий и файлов Open WebUI."""
import json
import re

from .reference_owui_flow import owui_release
from .reference_owui_send import owui_raster


def owui_idle(started, turns, watched, since, now, timeout):
    for mid, start in list(started.items()):
        if now - start >= 24 * 3600:
            turns.pop(mid, None)
            started.pop(mid, None)
    return not watched and not turns and now - since >= timeout


def owui_session_id(body):
    try:
        sid = json.loads(body)["sid"]
    except (ValueError, KeyError, TypeError):
        return None
    return sid if isinstance(sid, str) and sid else None


def owui_settle(event, turns, started, inactive, now):
    release = owui_release(event, turns)
    if release is None:
        return False, None
    messages, unknown, notice = release
    if unknown:
        inactive[event["chat_id"]] = now
        if len(inactive) > 128:
            inactive.pop(next(iter(inactive)))
    for mid in messages:
        del turns[mid]
        started.pop(mid, None)
    return True, notice


def owui_upload_mime(raw):
    mime = raw.split(";")[0].strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9!#$&^_.+-]{0,63}/[a-z0-9][a-z0-9!#$&^_.+-]{0,127}", mime):
        mime = "application/octet-stream"
    return mime, owui_raster(mime)


def owui_file_headers(mime):
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
               "Content-Security-Policy": "sandbox; default-src 'none'"}
    if not mime.lower().startswith(("image/", "audio/", "video/")) or mime.partition(";")[0].strip().lower() == "image/svg+xml":
        headers["Content-Disposition"] = "attachment"
    return headers


def owui_event_stream(event):
    kind = event["type"]
    payload = {key: value for key, value in event.items() if key != "type"}
    return f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=True, allow_nan=False)}\n\n", (
        kind == "link" and event.get("state") == "relogin")
