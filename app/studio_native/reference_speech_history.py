"""Выбор источника речи, возобновление записи и правки расшифровки."""
from urllib.parse import unquote

from .reference_agent_json import json_encode
from .reference_media_index import media_disposition
from .reference_media_inventory import media_range
from .reference_narration import speech_filename
from .reference_scan_jobs import document_integer
from .reference_speech import apply_edits
from .reference_speech_records import speech_chat_cursor, speech_clip_limit, speech_previous
from .reference_transcript_history import transcript_edits, transcript_name
from .reference_uploads import audio_type


def speech_latest(uid, conn, model, order):
    completed = " AND state = 'done'" if conn.kind != "srvllm" else ""
    return (f"SELECT voice FROM speeches WHERE user_id = ? AND connection_id = ? AND model = ?"
            f" AND deleted IS NULL{completed} ORDER BY {order} DESC, rowid DESC LIMIT 1", (uid, conn.id, model))


def speech_chat_query(uid, before, ident, limit):
    where, args = speech_chat_cursor(uid, before, ident, limit)
    return ("SELECT chat_id FROM speeches WHERE user_id = ? AND deleted IS NULL" + where
            + " GROUP BY chat_id ORDER BY chat_created DESC, chat_id DESC LIMIT ?", args)


def speech_source_refusal(servers, restriction, code, message, external):
    if not servers:
        return None
    if restriction:
        if all(external(server["url"]) for server in servers):
            return restriction
        code = "read_mcp_internal"
    return {"code": code, "message": message}


def speech_origin(uid, origin):
    return (("SELECT m.cleaner_request FROM messages m JOIN chats c ON c.id = m.chat_id"
             " WHERE m.id = ? AND c.user_id = ?", (origin, uid)),
            ("SELECT connection_id FROM chats WHERE user_id = ? AND (id = ? OR id ="
             " (SELECT chat_id FROM messages WHERE id = ?))", (uid, origin, origin)))


def speech_translation_routed(row):
    if row is None:
        return False
    if row["has_context"]:
        return True
    if row["cleaner_used"] is not None:
        return bool(row["cleaner_used"])
    if row["connection_id"] is None:
        return False
    return None


def speech_patch(row, kept, fields, queued, now):
    text, conn, model, voice, name, language, source, _ = fields
    previous = speech_previous(row, kept)
    return ("UPDATE speeches SET text = ?, connection_id = ?, model = ?, voice = ?, voice_name = ?, language = ?,"
            " state = 'queued', detail = ?, media_id = NULL, duration = NULL, finished = NULL, queued = ?,"
            " previous = ?, previous_media_id = ?, mcp_source = ? WHERE id = ?",
            (text, conn.id if conn else None, model, voice, name, language, queued, now, previous,
             row["media_id"], json_encode(source) if source else None, row["id"]))


def speech_download_headers(filename, limit, extension):
    name = speech_filename(filename, limit).removesuffix(".mp3") + "." + extension
    return {"Content-Disposition": media_disposition(name), "Cache-Control": "no-store"}


def speech_part(data, suffix, spec):
    mime = "audio/wav" if suffix == ".wav" else "audio/mpeg"
    status, start, length, fields = media_range(spec, len(data))
    headers = {"Cache-Control": "no-store", "Accept-Ranges": "bytes"} | fields
    return data[start:start + length], status, None if status == 416 else mime, headers


def speech_cached_limits(conn, configured, cache, now, ttl, limits, fallback):
    if configured is not None:
        return None, limits(configured)
    if not (conn.s06 or conn.kind == "srvllm"):
        return None, fallback
    key = (conn.id, conn.base_url)
    cached = cache.get(key)
    if cached is not None and now - cached[0] < ttl:
        return None, cached[1]
    return key, None


def speech_store_limits(cache, key, status, body, minimum, limits, fallback, now):
    cacheable, seconds = speech_clip_limit(status, body, minimum)
    if not cacheable:
        return fallback
    found = limits(seconds) if seconds else fallback
    cache[key] = (now, found)
    return found


def transcript_headers(headers):
    language = unquote(headers.get("x-studio-language", "")).strip()
    model = unquote(headers.get("x-studio-model-encoded", "")) or headers.get("x-studio-model")
    conn = document_integer(headers.get("x-studio-connection", ""), 19)
    return language, conn, model or None


def transcript_file_info(headers, maximum, extensions):
    name = transcript_name(headers.get("x-studio-name", ""), maximum)
    mime = audio_type(headers.get("content-type", ""), name, extensions)
    length = document_integer(headers.get("content-length", ""), 19)
    return name, mime, length, headers.get("x-studio-minutes", "")


def transcript_patch(row, segments, checked, prefix, suffix):
    edits = transcript_edits(row["edits"])
    shown, edited, text = apply_edits(segments, edits, checked, prefix, suffix)
    return shown, json_encode(edits, ensure_ascii=False) if edited else None, text


def transcript_response(row, segments, files):
    row["segments"] = segments
    if files:
        row["files"] = [dict(file) for file in files]


def transcript_payload(segments, raw):
    return json_encode({"segments": segments, "raw": raw}, ensure_ascii=False).encode("utf-8")
