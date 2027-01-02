"""Штатное ветвление Claude SDK; оригинальную сессию и файлы проекта не меняем."""

import uuid

import claude_agent_sdk

from . import sessions
from .errors import Refused
from .native import core


def claude(project, chat, before=None):
    point = core.claude_fork_point(sessions.get_session_messages(chat, directory=str(project)), before)
    if point is None:
        raise Refused("not_found", "У чата ещё нет истории для ветвления")
    if not point:
        raise Refused("invalid", "Точка ветвления отсутствует в истории")
    cutoff, draft = point["cutoff"], point["draft"]
    if before is not None and cutoff is None:
        return {"chat": str(uuid.uuid4()), "draft": draft}
    try:
        result = claude_agent_sdk.fork_session(chat, directory=str(project), up_to_message_id=cutoff)
    except FileNotFoundError:
        raise Refused("not_found", "Сессия не найдена на компьютере") from None
    except (ValueError, AttributeError):
        raise Refused("unsupported", "Обновите Claude Code и SDK для ветвления этой сессии") from None
    return {"chat": result.session_id, "draft": draft}
