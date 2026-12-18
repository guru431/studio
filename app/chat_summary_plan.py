"""Планирование пересказа, размер порций и оценка окна диалога."""
import chat_core
import chat_limits
import mcp_sections


def _history_end(messages: list[dict]) -> int:
    """Индекс запроса пользователя, который должен остаться целиком."""
    return next((i for i in range(len(messages) - 1, -1, -1) if messages[i]["role"] == "user"), 0)


def _can_summarize(conn, messages, limit, ratio: float, extra: int, *, mcp_model=False) -> bool:
    """Ход поместится после пересказа: системное сообщение, сообщение хода, описания инструментов (`extra`
    токенов) и пересказ — в долю SUMMARY_THRESHOLD окна."""
    end = _history_end(messages)
    return ((mcp_model or (conn is not None and conn.proxied and not conn.cleaner)) and end > 1
            and chat_core.estimate_tokens([messages[0], *messages[end:]], ratio) + extra + chat_limits.SUMMARY_TOKENS
            <= int((limit - chat_limits.RESERVE_TOKENS) * chat_limits.SUMMARY_THRESHOLD))


def _summary_batch(limit: int, ratio: float | None = None) -> int:
    """Знаков расшифровки в одном запросе пересказа: сам запрос тоже ограничен контекстом."""
    if ratio is None:
        ratio = chat_limits.DEFAULT_RATIO
    return (int((limit - chat_limits.RESERVE_TOKENS - chat_limits.SUMMARY_TOKENS - chat_core.estimate_tokens([{"content": chat_limits.SUMMARY_NOTE}], ratio)) * ratio)
            - max(len(chat_limits.SUMMARY_END), len(chat_limits.SUMMARY_REPAIR)))


def _summary_turns(messages):
    """Резюме видит текст и выдержки, фото остаются в истории чата."""
    for item in messages:
        content = item["content"]
        if isinstance(content, list):
            content = "\n".join(p["text"] if p["type"] == "text" else "[image]" for p in content)
        yield f'{item["role"]}: {content}'


def _summary_plan(turns: list[dict], limit: int, rate: float, *, mcp_tool=None, seed="") -> "tuple[str, int] | None":
    transcript = "\n\n".join(_summary_turns(turns))
    batch = _summary_batch(limit, rate)
    if mcp_tool:
        plain, part, count = mcp_sections.chat_text_layout(mcp_tool)
        framing = len("Summary so far:\n\n\nTranscript:\n") + max(len(chat_limits.SUMMARY_END), len(chat_limits.SUMMARY_REPAIR))
        if plain is not None and len(transcript) <= batch and len(transcript) + len(seed) + framing <= plain:
            return transcript, batch
        head = max(len(seed), int(chat_limits.SUMMARY_TOKENS * rate)) + framing
        if plain is not None and batch + head > plain:
            capacity = max(plain, part * count if part is not None else (batch + head if count else 0))
            # MCP has no calibrated input ratio for this connection. Leave room for dense transcripts
            # and for the previous handoff in both the token window and the JSON schema.
            batch = min(_summary_batch(limit, min(rate, chat_limits.RATIO_RANGE[0])), capacity - head)
    return (transcript, batch) if batch > 0 and len(transcript) <= batch * chat_limits.SUMMARY_ROUNDS else None
