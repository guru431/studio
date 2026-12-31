"""Планирование пересказа, размер порций и оценка окна диалога."""
from studio_native import core


_history_end = core.history_end


def _can_summarize(conn, messages, limit, ratio: float, extra: int, *, mcp_model=False) -> bool:
    """Ход поместится после пересказа: системное сообщение, сообщение хода, описания инструментов (`extra`
    токенов) и пересказ — в долю SUMMARY_THRESHOLD окна."""
    return core.chat_can_summarize(conn, messages, limit, ratio, extra, mcp_model)


def _summary_plan(turns: list[dict], limit: int, rate: float, *, mcp_tool=None, seed="") -> "tuple[str, int] | None":
    return core.chat_plan_summary(turns, limit, rate, mcp_tool, seed)
