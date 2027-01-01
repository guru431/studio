"""Планирование пересказа, размер порций и оценка окна диалога."""
from studio_native import core


_history_end = core.history_end


# Ход поместится после пересказа: системное сообщение, сообщение хода, описания инструментов (`extra`
# токенов) и пересказ — в долю SUMMARY_THRESHOLD окна.
_can_summarize = core.chat_can_compact
_summary_plan = core.chat_summary_plan
