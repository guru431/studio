"""Планирование пересказа, размер порций и оценка окна диалога."""
import chat_core
import chat_limits
import mcp_sections
from studio_native import core


def _history_end(messages: list[dict]) -> int:
    """Индекс запроса пользователя, который должен остаться целиком."""
    return core.history_end(messages)


def _can_summarize(conn, messages, limit, ratio: float, extra: int, *, mcp_model=False) -> bool:
    """Ход поместится после пересказа: системное сообщение, сообщение хода, описания инструментов (`extra`
    токенов) и пересказ — в долю SUMMARY_THRESHOLD окна."""
    end = _history_end(messages)
    return ((mcp_model or (conn is not None and conn.proxied and not conn.cleaner)) and end > 1
            and chat_core.estimate_tokens([messages[0], *messages[end:]], ratio) + extra + chat_limits.SUMMARY_TOKENS
            <= int((limit - chat_limits.RESERVE_TOKENS) * chat_limits.SUMMARY_THRESHOLD))


def _summary_plan(turns: list[dict], limit: int, rate: float, *, mcp_tool=None, seed="") -> "tuple[str, int] | None":
    layout = mcp_sections.chat_text_layout(mcp_tool) if mcp_tool else (None, None, 0)
    budget = (chat_limits.RESERVE_TOKENS, chat_limits.SUMMARY_TOKENS, len(chat_limits.SUMMARY_NOTE),
              max(len(chat_limits.SUMMARY_END), len(chat_limits.SUMMARY_REPAIR)),
              chat_limits.SUMMARY_ROUNDS, chat_limits.RATIO_RANGE[0])
    return core.summary_plan(turns, limit, rate, layout, len(seed), budget)
