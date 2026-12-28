"""Эталон цикла запросов, повторов и последовательного пересказа."""
from .reference_conversation import summary_candidate
from .reference_streaming import round_payload, tool_refusal
from .reference_turn import spec_tokens


def round_history(task):
    if task.resume is None:
        from .reference import history_end
        task.history_end = history_end(task.messages)
    else:
        task.history_end = task.resume.get("history_end", 0)
        task.compacted = task.resume.get("compacted", False)
        task.forced = task.resume.get("forced", False)


def round_free_images(task, local):
    if task.conn is not None and not task.freed and task.conn.kind == "srvllm" and local(task.conn, task.model):
        task.freed = True
        return True
    return False


def round_request(task, specs, model, local, retry, mcp_output):
    mcp = None
    if mcp_output is not None and task.mcp_model_sid is not None and task.limit is not None:
        mcp = task.limit, task.spec_size, task.ratio, mcp_output
    thinking = None
    if task.conn is not None and task.thinking is not None and local(task.conn, task.model):
        thinking = False if retry else task.thinking
    return round_payload(task.params, model, task._request(bool(specs)), specs, thinking, mcp)


class TurnRounds:
    def __init__(self, maximum):
        self.maximum = maximum
        self.retried = False
        self.retries = 0

    def offer(self, task, extra, builtin):
        specs = extra + builtin if task.rounds < self.maximum else []
        task.spec_size = spec_tokens(specs, task.ratio)
        first = bool(specs) and task.rounds == 0 and task.resume is None
        return specs, first, first and not extra

    def accept(self, task, ending, limits, local):
        if ending is limits.TOOLS_REFUSED:
            task.builtin_off = self.retried = True
            return "retry", None, False
        if ending is limits.TOO_LONG:
            if task._answer_limit_too_big():
                return "stop", limits.PARAM_TOO_BIG, False
            if task.forced or task.limit is None:
                return "stop", limits.TOO_LONG_WORDS, False
            task.forced = True
            return "compact", None, False
        if ending == limits.BUSY:
            return ("release" if round_free_images(task, local) else "wait"), None, False
        cache = self.retried and task.conn is not None
        self.retried = False
        if ending == "length" and self.retries < limits.LENGTH_RETRIES:
            self.retries += 1
            return "continue", None, cache
        return "ready", None, cache


def round_tools(task, offer, calls, ending):
    if not (offer and calls and ending not in (None, "length")):
        return None
    task.rounds += 1
    task.part_round = False
    return task.parts


def round_count(task, calls, before):
    if task.parts > before and all(c.name == "run_part" for c in calls):
        task.rounds -= 1


def usage_payload(payload, cache, ident, recipient):
    if cache.get(ident) == recipient:
        return False, payload
    return True, {**payload, "stream_options": {"include_usage": True}}


def refused_usage(cache, ident, recipient, maximum):
    if ident not in cache and len(cache) >= maximum:
        del cache[next(iter(cache))]
    cache[ident] = recipient


def round_refusal(task, text, offer, builtin_only, profiles, limits):
    if limits.CONTEXT_REFUSED.search(text):
        return "length", None, limits.TOO_LONG
    effort = profiles.refusal(text, {k: v for k, v in task.params.items() if k in profiles.EFFORT_PARAMS})
    if effort is not None:
        return "effort", effort, None
    refused = profiles.refusal(text, task.sampling, sampling=task.sampling)
    if refused is not None:
        return "sampling", refused, None
    unsupported = tool_refusal(text, builtin_only, profiles.REJECTED) if offer else None
    if unsupported == "builtin":
        return "builtin", None, limits.TOOLS_REFUSED
    if unsupported:
        return "unsupported", limits.NO_MCP if task.mcp and task.mcp.specs else limits.NO_WEB_TOOLS, None
    refused = profiles.refusal(text, task.params)
    return ("profile" if refused is not None else None), refused, None


def round_text_calls(task, text, ending, local):
    return not (ending in (None, "length") or "<tool_call>" not in text or task.conn is None
                or not local(task.conn, task.model) or task.conn.cleaner or task.conn.routed)


class SummaryBatches:
    def __init__(self, transcript, batch, seed, limit):
        if batch <= 0:
            raise ValueError("batch")
        self.transcript = transcript
        self.batch = batch
        self.summary = seed
        self.limit = limit
        self.offset = 0
        self.repair = False
        self.retried = False

    def next(self, limits):
        if self.offset >= len(self.transcript):
            return None
        return (self.summary, self.transcript[self.offset:self.offset + self.batch],
                limits.SUMMARY_REPAIR if self.repair else limits.SUMMARY_END)

    def accept(self, error, ending, text, limits):
        if ending is limits.BUSY:
            return None, limits.SUMMARY_BUSY
        chunk = self.transcript[self.offset:self.offset + self.batch]
        candidate = summary_candidate(text, self.summary, chunk, self.limit)
        if error or ending not in ("stop", "length") or candidate is None:
            return None, error
        if candidate:
            self.summary = candidate
            self.offset += self.batch
            self.repair = False
        elif self.retried:
            return None, limits.SUMMARY_FAILED
        else:
            self.retried = self.repair = True
        return None
