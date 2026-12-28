"""Эталон сжатия, выдачи результатов инструментов и потока хода."""
import math
from .reference_conversation import summary_boundary
from .reference_requests import fit_result, sane_strings, tool_request
from .reference_streaming import compact_budget
from .reference_response import chat_end, chat_event


class TurnCompaction:
    def __init__(self, task, specs, force, limits, message_limit):
        self.needed, self.error = False, None
        if task.limit is None or task.history_end < 2:
            self.error = limits.TOO_LONG_WORDS if force else None
            return
        if task.compacted and not force:
            return
        self.request = task._request(bool(specs))
        self.force = force or task.mcp_model_sid is not None and len(self.request) > message_limit(task.mcp_model_tool)
        self.budget, self.target, self.overhead, self.used = compact_budget(
            self.request, specs, task.params, task.ratio, task.limit, limits.RESERVE_TOKENS, limits.SUMMARY_THRESHOLD)
        self.needed = self.force or self.used > self.target

    def select(self, task, ids, limits, skill_of):
        if not self.needed:
            return None
        if len(ids) != task.history_end:
            self.error = limits.TOO_LONG_WORDS if self.force else None
            return None
        boundary = task.history_end if self.force else summary_boundary(
            self.request, task.history_end, task.ratio, self.target, self.overhead + limits.SUMMARY_TOKENS, skill_of)
        if boundary is None:
            return None
        rate = min(task.ratio, limits.RATIO_RANGE[0]) if self.force and task.compacted else task.ratio
        task.compacted = True
        return boundary, rate, self.request[1:boundary], ids[:boundary - 1]

    def failure(self, words, limit, too_big, fallback):
        if self.force:
            return words or fallback
        return (words or too_big(self.used, limit).detail["message"]) if self.used > self.budget else None


def turn_request_messages(task, offer, specs, limits, mcp_note):
    note = ""
    if offer and task.tools:
        names = ", ".join(spec["function"]["name"] for spec in specs(task.tools))
        note = limits.WEB_NOTE.format(tools=names)
    return tool_request(task.messages, note, bool(offer and task.mcp and task.mcp.specs),
                        limits.WEB_UNAVAILABLE_NOTE, mcp_note, task.mcp_rules)


def turn_fit_result(task, step, limits):
    if task.limit is None or "error" in step:
        return step
    budget = task.limit - limits.RESERVE_TOKENS
    cost = math.ceil(len(step["text"]) / task.ratio)
    used = task._compact_tool_results(budget - cost, offer=True)
    return fit_result(step, budget, used, cost, task.ratio, limits.CUT_CONTEXT, limits.NO_ROOM)


def turn_retain_queries(chat, uid):
    return (("SELECT a.name, a.text FROM attachments a JOIN messages m ON m.id=a.message_id "
             "WHERE m.chat_id=? AND a.user_id=? AND m.role='user' AND m.unchosen=0 AND m.status IN ('done','stopped') "
             "AND a.kind='document' AND a.source_transcript_id IS NULL AND a.cleaner_used=0 "
             "AND a.chars BETWEEN 1 AND 1024 AND length(a.text) BETWEEN 1 AND 1024", (chat, uid)),
            ("SELECT content, skill FROM messages WHERE chat_id=? AND role='user' AND unchosen=0 "
             "AND status IN ('done','stopped') ORDER BY created, rowid LIMIT 1", (chat,)))


def turn_web_action(task, call, kind, n, web, limits):
    if n >= limits.CALLS_PER_ROUND:
        return None, {"kind": kind, **web.asked(kind, call.arguments), "error": limits.TOO_MANY}
    if kind == "unknown":
        return None, {"kind": kind, "error": web.NOT_OFFERED}
    if not task.tools or not task._web_on():
        task.tools = []
        return None, {"kind": kind, **web.asked(kind, call.arguments), "error": limits.WEB_OFF}
    return {"kind": kind, "label": web.label(kind, web.args_of(call.arguments) or {})}, None


def turn_mcp_action(task, call, n, hint, needed, args_of, limits):
    _, tool, server, _ = task.mcp.calls[call.name]
    if n < limits.CALLS_PER_ROUND and call is not task.confirmed and needed(hint, args_of(call.arguments)):
        return None, None, (server, tool)
    event = {"kind": "mcp", "label": f"{server} · {tool}"}
    if n >= limits.CALLS_PER_ROUND:
        return event, {"kind": "mcp", "server": server, "tool": tool, "error": limits.TOO_MANY}, None
    return event, None, None


def turn_builtin_action(name, kind, n, limits):
    event = {"kind": kind, "label": name}
    if n >= limits.CALLS_PER_ROUND:
        return event, {"kind": kind, "error": limits.TOO_MANY}
    return event, None


def turn_tool_response(task, call, step, for_model):
    task.messages.append({"role": "tool", "tool_call_id": call.id, "content": for_model(step)})


def turn_cleaner_piece(task, kind, data, limits):
    data = sane_strings(data)
    if isinstance(data.get("text"), str):
        task.content = data["text"]
        if task.answer.clip(limits.ANSWER_MAX, limits.CUT_SIZE):
            return None, "Ответ слишком длинный"
        task.fresh = True
        task.put("replace", {"text": task.content})
        task._save()
    raw = error = None
    if kind == "done":
        if isinstance(data.get("raw"), str) and len(data["raw"]) <= limits.ANSWER_MAX:
            raw = data["raw"]
        if data.get("status") != "done":
            error = data.get("error") or "Ответ Cleaner оборвался"
    return raw, error


def turn_completion(task, ending, calls, text, continuing, limits):
    reason = chat_end(ending, bool(calls), text, task.content, task.mcp_model_sid is not None, continuing)
    if reason == "empty":
        return limits.NO_ANSWER
    if reason == "lost":
        return limits.CUT_OFF
    if reason == "length":
        task.answer.append(limits.CUT_LENGTH)
        return limits.CUT_LENGTH_REASON


def turn_scan_query(scans):
    marks = ", ".join("?" * len(scans))
    return f"SELECT state, detail FROM scans WHERE id IN ({marks})", tuple(scans)


def turn_scan_progress(task, progress, rows, deadline, idle, now, timeout):
    page, pages = progress
    current = {"page": page, "pages": pages}
    if task.scan_state != current:
        deadline = now() + timeout
        task.scan_state = current
        task.fresh = True
        task.put("ocr", current)
    return deadline, all(r["state"] == "done" for r in rows) and idle(task.user_id)


def turn_checkpoint(task, now, every):
    if now - task.saved >= every:
        task.saved = now
        return ("UPDATE messages SET content = ?, reasoning = ?, reasoning_sec = ? WHERE id = ? AND status = 'streaming'",
                (task.content, *task.thought_out(), task.message_id))


class ChatFeed:
    def __init__(self, checked, interval):
        self.checked, self.interval = checked, interval

    def accept(self, kind, data, now, digest, active):
        if digest is not None and kind not in ("done", "error") and (kind == "ping" or now - self.checked >= self.interval):
            self.checked = now
            if not active(digest):
                return None
        return chat_event(kind, data)
