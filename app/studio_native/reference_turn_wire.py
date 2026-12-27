"""Проверки кадра, отказов и совместимости хода с мостом."""
from pathlib import PurePosixPath, PureWindowsPath
import re

RES_HEAD = re.compile(r'\{\s*"t"\s*:\s*"res"\s*,\s*"id"\s*:\s*"([0-9a-f]{1,64})"')
SURROGATE = re.compile(r"[\ud800-\udfff]")


def response_head(text, frame_max, event_max):
    if not isinstance(text, str) or len(text) > frame_max:
        raise ValueError("frame")
    if not text.isascii() and (SURROGATE.search(text) or len(text) > frame_max // 4 and len(text.encode()) > frame_max):
        raise ValueError("frame")
    if len(text) > event_max:
        head = RES_HEAD.match(text)
        if head is None:
            raise ValueError("frame")
        return head[1]


def bridge_refusal(frame, code_max, message_max):
    code = frame.get("code")
    message = frame.get("message")
    extra = {}
    if type(frame.get("left")) is int:
        extra["left"] = frame["left"]
    if isinstance(frame.get("version"), str) and not SURROGATE.search(frame["version"]):
        extra["version"] = frame["version"]
    return (SURROGATE.sub("�", code[:code_max]) if isinstance(code, str) and code else "bridge",
                       SURROGATE.sub("�", message[:message_max]) if isinstance(message, str) else "", extra)


def turn_limits(hello, legacy, maximums):
    limits = hello.get("limits") if isinstance(hello, dict) else None
    if not isinstance(limits, dict):
        return dict(legacy)
    return {key: min(value, maximum) if type(value := limits.get(key)) is int and value >= 0 else legacy[key]
            for key, maximum in maximums.items()}


def turn_settings(android, engine, body):
    if android:
        if engine != "studio" or body.access not in (None, "default") or body.agent_mode or body.additional_directories:
            raise ValueError("Выберите режим управления телефоном")
        required = "android_system" if body.android_mode == "system" else None
        return ({"android_mode": body.android_mode} if body.android_mode else {}), required
    if body.android_mode:
        raise ValueError("Режим телефона доступен только на Android")
    extra = body.model_dump(include={'agent_mode', 'additional_directories'}, exclude_none=True)
    if not extra:
        return {}, None
    if engine == "antigravity" and "agent_mode" not in extra:
        return extra, "directories"
    if engine == "opencode":
        return extra, "opencode_features"
    raise ValueError("Эти настройки недоступны у выбранного помощника")


def turn_directories(directories):
    return not any(not 1 <= len(path) <= 1024 or not (PurePosixPath(path).is_absolute() or PureWindowsPath(path).is_absolute())
                   or any(ord(c) < 32 or c in '*?' for c in path) for path in directories)


def turn_support(hello, access, images, attachments):
    if access and not hello.get("chat_state"):
        return "обновите мост для выбора прав доступа"
    if images and hello.get("images") is not True:
        return "обновите мост на компьютере для отправки изображений"
    if attachments and hello.get("attachments") is not True:
        return "обновите мост на компьютере для отправки вложений"
    if not hello.get("large_attachments"):
        sizes = [len(item["data"]) // 4 * 3 - item["data"][-2:].count("=") for item in [*images, *attachments]]
        if any(size > 5 * 1024 * 1024 for size in sizes) or sum(sizes) > 8 * 1024 * 1024:
            return "Обновите мост на компьютере для вложений до 10 МиБ и 30 МиБ на сообщение"


def turn_choice(catalog, model_id, effort):
    efforts = catalog.get("efforts", ())
    if model_id is not None:
        model = next((m for m in catalog.get("models", ()) if m["id"] == model_id), None)
        if model is None:
            return "model"
        efforts = model.get("efforts", efforts)
    if effort is not None and effort not in efforts:
        return "effort"
