"""Числовые сведения подзадачи; тексты, пути и ответы не сохраняются."""

from .native import core

FIELDS = ("started_at", "ended_at", "duration_ms", "total_tokens")
ACTIVE = ("running", "inProgress", "pending", "waiting")
TERMINAL = ("completed", "failed", "errored", "stopped", "shutdown", "interrupted")


number = core.history_number
timestamp = core.task_timestamp
update = core.task_update


def numeric(row):
    return core.task_numeric(row, FIELDS)
