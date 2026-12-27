"""Проверка операций с файлами моста, вложений, веб-предпросмотра и пульта телефона."""
import json
import re
from urllib.parse import unquote

from .reference_desktop_view import desktop_start
from .reference_events import project_path
from .reference_remote_files import upload_span


def project_edit(raw, path_limit, size_limit):
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise ValueError("invalid")
    if not project_path(body.get("path"), path_limit):
        raise ValueError("path")
    text, version = body.get("text"), body.get("version")
    if not isinstance(text, str) or not isinstance(version, str):
        raise ValueError("invalid")
    try:
        size = len(text.encode())
    except UnicodeEncodeError:
        raise ValueError("invalid") from None
    if size > size_limit:
        raise OverflowError("size")
    return {"path": body["path"], "text": text, "version": version}


def project_file_operation(op, path, destination, maximum):
    if not project_path(path, maximum) or destination is not None and not project_path(destination, maximum):
        raise ValueError("path")
    if not path or (op == "move") != (destination is not None) or destination == "":
        raise ValueError("invalid")
    return {"operation": op, "path": path, "destination": destination}


def project_upload_name(header, maximum):
    try:
        path = unquote(header, errors="strict")
    except UnicodeDecodeError:
        raise ValueError("path") from None
    if not path or not project_path(path, maximum):
        raise ValueError("path")
    return path


def project_upload_part(token, content_range, length, replace):
    span = upload_span(token, content_range, length)
    if not span or replace:
        raise ValueError("invalid")
    offset, total = span
    return {"transfer": token, "offset": offset, "total": total}, 60 if offset + length == total else None


def project_pdf_text(raw):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("invalid") from None
    if not text.strip():
        raise ValueError("empty")
    return text


def project_preview_text(data, maximum, skill):
    text = data.get("text")
    if not isinstance(text, str):
        raise ValueError("bridge")
    try:
        size = len(text.encode("utf-8", "surrogatepass" if skill else "strict"))
    except UnicodeEncodeError:
        raise ValueError("bridge") from None
    if size > maximum:
        if skill:
            raise ValueError("bridge")
        raise OverflowError("size")
    return text


def visualization_source(source, suffixes):
    return source.lower().endswith(suffixes), bool(re.match(r"[A-Za-z]:|[\\/]", source))


def visualization_directory(projects, pid):
    return next((row["dir"] for row in projects.get("items", []) if isinstance(row, dict)
                 and row.get("pid") == pid and isinstance(row.get("dir"), str)), "")


def project_image_payload(data, inline, maximum):
    image = data.get("image") if inline else data
    if not isinstance(image, dict):
        raise ValueError("bridge")
    if isinstance(image.get("data"), str) and len(image["data"]) > (maximum + 2) // 3 * 4:
        raise OverflowError("size")
    return image


def project_image_mime(kind, width, height):
    mime = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp", "GIF": "image/gif"}.get(kind)
    if not mime:
        raise ValueError("format")
    if width * height > 16_000_000:
        raise OverflowError("pixels")
    return mime


def desktop_operation(op, values, android):
    if android and (op == "clipboard" or values.get("monitor", 0) != 0):
        raise ValueError("android")
    return "desktop_" + op


def desktop_open(data, android):
    if data.get("waiting") is True and android:
        return {"waiting": True}, 202
    result = desktop_start(data)
    if "touch" in data and android:
        result["touch"] = data["touch"] is True
    return result, 200
