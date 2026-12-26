"""Подготовка уведомлений, настройки и тихие часы устройств."""
import json


def notice_text(text, lang, fallback):
    return text if isinstance(text, str) else text.get(lang, text[fallback])


def push_fields(title, body, lang, fallback, href, tag):
    return {"title": notice_text(title, lang, fallback), "body": notice_text(body, lang, fallback),
            "href": href, "tag": tag}


def ntfy_fields(title, body, lang, fallback, topic, click):
    return {"topic": topic, "title": notice_text(title, lang, fallback),
            "message": notice_text(body, lang, fallback), "click": click, "priority": 4}


def ntfy_settings(row, old, default_server, suffix):
    if row:
        return {"server": row["server"], "topic": row["topic"], "enabled": bool(row["enabled"]),
                "has_token": bool(row["has_token"]), "configured": True}
    return {"server": old["server"] if old else default_server,
            "topic": old["topic"][:31] + "-" + suffix if old else "",
            "enabled": False, "has_token": bool(old and old["has_token"]), "configured": False}


def notice_screens(seen, now, lifetime, expired):
    if expired:
        return [key for key, stamp in seen.items() if now - stamp >= lifetime]
    return [key for key, stamp in seen.items() if now - stamp < lifetime]


def notice_muted(rows, kind, now, local_minute):
    muted = []
    for row in rows:
        if kind in json.loads(row["off"]):
            muted.append(row["digest"])
            continue
        start, end = row["quiet_from"], row["quiet_to"]
        if start is not None and end is not None:
            minute = local_minute(now, row["timezone"])
            quiet = start <= minute < end if start < end else minute >= start or minute < end
            if quiet:
                muted.append(row["digest"])
    return muted


def notice_prefs(row, zone, kinds, default):
    if row is None:
        return {"off": [], "quiet_from": None, "quiet_to": None, "remind": default, "timezone": zone}

    def clock(minute):
        return None if minute is None else f"{minute // 60:02d}:{minute % 60:02d}"

    off = json.loads(row["off"])
    return {"off": [k for k in kinds if k in off], "quiet_from": clock(row["quiet_from"]),
            "quiet_to": clock(row["quiet_to"]), "remind": row["remind"], "timezone": zone}


def notice_values(body):
    def minute(text):
        return None if text is None else int(text[:2]) * 60 + int(text[3:])

    return json.dumps(sorted(set(body.off))), minute(body.quiet_from), minute(body.quiet_to), body.remind
