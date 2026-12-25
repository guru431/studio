"""Сообщения yt-dlp, метаданные дорожек и текст субтитров."""


def yt_words(err, closed) -> str:
    text = err.decode("utf-8", "replace")
    if "HTTP Error 429" in text:
        return "YouTube временно ограничил запросы — попробуйте позже"
    if "not a bot" in text.lower():
        return "YouTube требует подтверждения, что запрос не от бота — с адреса сервера субтитры сейчас не получить"
    if any(s in text for s in closed):
        return "ролик закрыт или недоступен"
    return "субтитры не получены"


def playlist_view(data):
    rows = [e for e in data["entries"][:30] if isinstance(e, dict)]
    count = data.get("playlist_count") or next((e["playlist_count"] for e in rows if e.get("playlist_count")), None)
    return {"title": data.get("title"), "count": count or (len(rows) if len(rows) < 30 else None),
            "entries": [{"title": e.get("title"), "duration": e.get("duration")} for e in rows]}


def video_details(info, canon):
    return {"public": info.get("availability") == "public",
            "live": bool(info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming")),
            "url": canon, "language": info.get("language") or "",
            "audio": any(f.get("acodec") not in (None, "none") for f in info.get("formats") or []
                         if isinstance(f, dict))}


def timed_track(info, key, auto, text, srt):
    return {"text": text, "srt": srt, "language": key.removesuffix("-orig"), "automatic": auto,
            "translated": auto and any("tlang=" in str(f.get("url", "")) for f in info["automatic_captions"][key]
                                       if isinstance(f, dict))}


def youtube_result(info, vid, canon, key, body, limit):
    from .reference import video_clock
    if len(body) > limit:
        body = body[:limit] + "\n\n[субтитры обрезаны]"
    title, channel = info.get("title") or "", info.get("channel") or info.get("uploader") or ""
    duration, lang = int(info.get("duration") or 0), key.removesuffix("-orig")
    return {"kind": "youtube", "id": vid, "url": canon, "title": title, "channel": channel,
            "duration": duration, "lang": lang,
            "text": f"{title} — {channel}, {video_clock(duration)}, язык {lang}\n{canon}\n\n{body}"}
