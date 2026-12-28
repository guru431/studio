"""Отметки завершения и просмотра сессий: завершение — одно на чат, просмотр — по учётке. Только идентификаторы,
без названий и переписки."""
import secrets

import clock
import state
from studio_native import core


def completed(aid: int, project: str, chat: str, finished: float | None = None) -> str:
    """`finished` — время конца хода, если он кончился раньше вести о нём (досланное завершение)."""
    return core.workspace_completed(state.DB, aid, project, chat, finished, secrets.token_hex, clock.NOW)


def forget(aid: int, chat: str) -> None:
    """Удалённая сессия: её отметка «непрочитано» и просмотры (`code_attention_seen` — каскадом)."""
    core.workspace_clear_attention(state.DB, aid, chat)


def revision(aid: int, project: str, chat: str) -> str | None:
    return core.workspace_revision(state.DB, aid, project, chat)


def seen(aid: int, project: str, chat: str, value: str, user_id: int) -> None:
    """Просмотр — у каждой учётки свой (`code_attention_seen`): участник не снимает отметку владельца и наоборот.
    Общий столбец `seen` пишется по-прежнему — его читает прежний код после отката."""
    # Запоздалый просмотр предыдущего ответа не снимает отметку нового завершения.
    core.agent_mark_read(state.DB, aid, project, user_id, [(chat, value)])


def unread(aid: int, user_id: int, since: dict[str, float] | None = None) -> list:
    """Завершения компьютера, не просмотренные учёткой, новые сверху. `since` — участнику: проект → время выдачи,
    более ранние завершения и чужие проекты не показываются."""
    return core.agent_unread(state.DB, aid, user_id, since)
