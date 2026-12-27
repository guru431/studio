"""Эталон состояния одного запроса к модели и подготовки продолжения."""
import hashlib
import json

from .reference_chat import edit_content
from .reference_generation import stream_choices
from .reference_mcp import clean_text
from .reference_requests import sane_strings
from .reference_streaming import stream_usage


class ChatRound:
    def __init__(self, silent, part, limits, parts, down):
        self.silent, self.part = silent, part
        self.limits, self.parts, self.down = limits, parts, down
        self.thought_chars = 0
        self.started, self.ending = None, None
        self.text = ""

    def feed(self, line, task, calls, usage, now):
        limits = self.limits
        if not line.startswith("data:"):
            return False, None
        data = line[len("data:"):].strip()
        if data == "[DONE]":
            self.ending = self.ending or "stop"
            return True, None
        try:
            chunk = json.loads(data, object_hook=sane_strings)
        except (ValueError, RecursionError):
            return False, None
        if not isinstance(chunk, dict):
            return False, None
        if error := chunk.get("error"):
            words = error.get("message") if isinstance(error, dict) else error
            if isinstance(words, str) and words.lower().startswith("litellm.apiconnectionerror"):
                return False, self.down
            return False, f"модель прервала ответ: {str(words)[:300]}"
        if stream_usage(chunk, None if self.silent else task.applied_parameters, usage) and not self.silent:
            task._report_tokens(usage)
        for thought, piece, fragments, finish in stream_choices(chunk):
            if self.started is None and (thought or fragments or piece):
                self.started = now()
            if not (self.silent or self.part) and thought and (error := task._think(thought)) is not None:
                return False, error
            if self.part and thought:
                self.thought_chars += len(thought)
                if self.thought_chars > (limits.STRAY_MAX if task.thinking is False else limits.REASONING_MAX):
                    return False, self.parts.LOOPED if task.thinking is False else self.parts.THINK_LONG
            if piece:
                self.text += piece
                if self.silent or self.part:
                    if len(self.text) > (limits.ANSWER_MAX if self.part else limits.SUMMARY_TOKENS * 6):
                        self.text = ""
                        return False, limits.NO_ANSWER
                else:
                    task._think_end()
                    task._delta(piece)
            if fragments and not calls.extend(fragments):
                return False, "Слишком много данных в вызовах инструментов"
            if finish:
                self.ending = finish
        if len(task.content) > limits.ANSWER_MAX:
            task.content = task.content[:limits.ANSWER_MAX] + limits.CUT_SIZE
            return False, "ответ слишком длинный — обрезан"
        return False, None


def mcp_thought(reply, silent, part, maximum):
    thought = reply.get("reasoning_content") or reply.get("reasoning")
    if isinstance(thought, str):
        if part and len(thought) > maximum:
            return True, None
        if not (silent or part):
            return False, clean_text(thought, maximum + 1)
    return False, None


def mcp_delta(text, size, silent, part, limits):
    if silent or part:
        if len(text) > (limits.ANSWER_MAX if part else limits.SUMMARY_TOKENS * 6):
            return "", limits.NO_ANSWER
        return "", None
    remaining = limits.ANSWER_MAX - size
    if len(text) > remaining:
        return text[:remaining] + limits.CUT_SIZE, "Ответ слишком длинный"
    return text, None


def stream_call_key(call, calls, args):
    name = call.name
    if name in calls:
        session, tool, _, _ = calls[name]
        name = f"mcp:{session.sid}:{tool}"
    try:
        text = json.dumps(call.arguments if args is None else args, sort_keys=True, ensure_ascii=False,
                          separators=(",", ":"))
    except RecursionError:
        text = call.arguments
    return hashlib.sha256(f"{name}\0{text}".encode()).hexdigest()


def held_tools(names, tools, open_world):
    return [name for name, kind in names.items() if kind in tools] + sorted(open_world)


def compacted_dialog(messages, boundary, head):
    rest = messages[boundary:]
    return [messages[0], {**rest[0], "content": edit_content(rest[0]["content"], head, True)}, *rest[1:]]


def summary_layout_fits(layout, limit):
    plain, part, count = layout
    return not (plain is not None and plain < limit and (not count or part is not None and part * count < limit))


def summary_request(summary, chunk, footer, model, openai, thinking, limits):
    prompt = f"Summary so far:\n{summary}\n\nTranscript:\n{chunk}"
    params = {"max_completion_tokens" if openai else "max_tokens": limits.SUMMARY_TOKENS}
    if thinking:
        params["thinking"] = False
    return {**params, "model": model, "stream": True,
            "messages": [{"role": "system", "content": limits.SUMMARY_NOTE}, {"role": "user", "content": prompt + footer}]}


def stream_sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
