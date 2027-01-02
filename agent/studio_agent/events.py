"""События хода (протокол §7): урезка строк до `CLIP`, предел события `EVENT_MAX`, текст блоков, разбор потока SDK,
карточки."""

import json

from claude_agent_sdk import AssistantMessage, StreamEvent, TextBlock, ToolResultBlock, ToolUseBlock, UserMessage

from . import history_images, limits
from .native import core

text_of = core.text_of


def clip(value, limit: int = limits.CLIP):
    return core.clip(value, limit)


class Ready(dict):
    """Кадр, уже закодированный в ASCII-JSON (`text`): писатель канала шлёт его как есть, второй раз не кодирует."""

    __slots__ = ("text",)


def ready(frame: dict) -> Ready:
    """Кадр и его ASCII-JSON (`allow_nan=False`: не кодируется — `ValueError`)."""
    r = Ready(frame)
    r.text = json.dumps(frame, ensure_ascii=True, allow_nan=False)
    return r


def bound(e: dict) -> dict:
    return core.bound_event(e, limits.EVENT_MAX, limits.CLIP_TIGHT)


def _limits():
    return limits.CLIP, limits.EVENT_MAX, limits.CLIP_TIGHT


class Feed(core.Feed):
    """Адаптер классов SDK. Позиции, текст, шаги и результаты хранит ядро."""

    def events(self, message, *, remember_images=None) -> list[dict]:
        if getattr(message, "parent_tool_use_id", None) is not None:
            return []  # подагент
        if isinstance(message, StreamEvent):
            return self.stream(message.event)
        if isinstance(message, AssistantMessage):
            return self.assistant(message.content, ToolUseBlock, TextBlock, _limits())
        if isinstance(message, UserMessage) and isinstance(message.content, list):
            out, images = self.results(message, ToolResultBlock, history_images, _limits())
            if remember_images and message.uuid and images:
                remember_images(message=history_images.CLAUDE_RESULT_PREFIX + message.uuid, images=images)
            return out
        return []


def ask_event(request_id: str, tool: str, data: dict, always: bool) -> dict:
    return core.ask_event(request_id, tool, data, always, _limits())
