"""Аргументы чтения и форматы внешних ответов."""
import re
from urllib.parse import parse_qs, urlsplit

from .reference_sources import youtube_path


def youtube_link(url, hosts):
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https"):
        return None
    return youtube_path(parts.hostname or "", parts.path, parts.query, hosts)


def playlist_command(url, hosts, program):
    try:
        parts = urlsplit(url)
        key = parse_qs(parts.query).get("list", [""])[0]
    except ValueError:
        raise ValueError("это не адрес ролика YouTube") from None
    if (parts.scheme not in ("http", "https") or parts.hostname not in hosts | {"youtu.be"}
            or not re.fullmatch(r"[a-zA-Z0-9_-]{2,100}", key)):
        raise ValueError("это не адрес ролика YouTube")
    return [program, "--ignore-config", "--no-cache-dir", "--flat-playlist", "--playlist-end",
            "30", "-J", "https://www.youtube.com/playlist?list=" + key]


def exa_search_request(query, limit):
    return {"query": query, "type": "auto", "numResults": limit, "contents": {"highlights": True}}


def exa_page_request(url, limit):
    try:
        parts = urlsplit(url)
    except ValueError:
        parts = None
    if parts is None or parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        raise ValueError("адрес страницы — только http или https")
    return {"urls": [url], "text": {"maxCharacters": limit}}


def page_content_type(content, encoding, torrent):
    kind = content.split(";", 1)[0].strip().lower()
    allowed = ({"application/x-bittorrent", "application/octet-stream"} if torrent else
               {"text/html", "application/xhtml+xml", "text/plain", "application/pdf"})
    if kind not in allowed:
        raise ValueError("content type")
    if encoding.lower() != "identity":
        raise ValueError("encoding")
    return kind


def web_model_text(step, nothing):
    return f"Ошибка инструмента: {step['error']}\n{nothing}" if "error" in step else step["text"]


def web_environment(deno, cache, windows):
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": "/nonexistent",
           "DENO_DIR": deno, "XDG_CACHE_HOME": cache}
    if windows is not None:
        env["SYSTEMROOT"] = windows
    return env
