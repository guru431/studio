"""Начальные быстрые действия «Агентов»; собственный список хранится в профиле учётки."""
from studio_native import core

DEFAULTS, LEGACY_VIDEO_ACTION = core.library_builtin_actions()


def for_account(saved: str | None) -> list[dict]:
    return core.agent_actions(saved, DEFAULTS, LEGACY_VIDEO_ACTION)
