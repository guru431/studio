"""Проверки ответов рабочего стола и совместимости событий с платформой."""
import base64
import re

from .reference_remote import clean_monitors

CONTROL = re.compile(r"[0-9a-f]{32}")


def desktop_status(data):
    if any(type(data.get(key)) is not bool for key in ("enabled", "active")):
        raise ValueError("desktop")
    resolutions = data.get("resolutions", [1600])
    if (not isinstance(resolutions, list) or not 1 <= len(resolutions) <= 16
            or any(type(value) is not int or not 640 <= value <= 2560 for value in resolutions)
            or len(set(resolutions)) != len(resolutions)):
        raise ValueError("desktop")
    return {"enabled": data["enabled"], "active": data["active"], "resolutions": resolutions}


def desktop_start(data):
    if not isinstance(data.get("control"), str) or not CONTROL.fullmatch(data["control"]):
        raise ValueError("desktop")
    monitors = clean_monitors(data.get("monitors"))
    if type(data.get("monitor")) is not int or data["monitor"] not in {item["id"] for item in monitors}:
        raise ValueError("desktop")
    return {"control": data["control"], "monitors": monitors, "monitor": data["monitor"]}


def desktop_frame(data, maximum, edge, monitor, android):
    image = data.get("image")
    if not isinstance(image, str) or not 4 <= len(image) <= maximum:
        raise ValueError("desktop")
    try:
        raw = base64.b64decode(image, validate=True)
    except ValueError:
        raise ValueError("desktop")
    if not raw.startswith(b"\xff\xd8\xff") or not raw.endswith(b"\xff\xd9"):
        raise ValueError("desktop")
    dimensions = {key: data.get(key) for key in ("width", "height", "screen_width", "screen_height")}
    if any(type(value) is not int or not 1 <= value <= (edge if key in ("width", "height") else 32768)
           for key, value in dimensions.items()) or data.get("monitor") != monitor:
        raise ValueError("desktop")
    if android:
        token, angle = data.get("frame_id"), data.get("orientation")
        if not isinstance(token, str) or not CONTROL.fullmatch(token) or type(angle) is not int or angle not in (0, 90, 180, 270):
            raise ValueError("desktop")
        dimensions.update(frame_id=token, orientation=angle)
    return {"image": image, **dimensions, "monitor": monitor}


def desktop_input(data, android):
    events = data["events"]
    touch = {"tap", "swipe", "double_tap", "long_press", "back", "home", "recents", "takeover", "release"}
    if android:
        return (len(events) == 1 and events[0]["type"] in touch | {"text"}
                and bool(data.get("frame_id")) and data.get("orientation") is not None)
    return not data.get("frame_id") and data.get("orientation") is None and not any(e["type"] in touch for e in events)


def desktop_clipboard(data, maximum):
    if not isinstance(data.get("text"), str) or len(data["text"]) > maximum or "\x00" in data["text"]:
        raise ValueError("desktop")
    return {"text": data["text"]}
