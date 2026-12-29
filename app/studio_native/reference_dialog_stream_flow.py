"""Подготовка кругов ответа и отдельных частей, распознавание вызовов и завершение потоков."""
from .reference_response import usage_detail
from .reference_streaming import offered_calls
from .reference_tool_execution import turn_part_start
from .reference_turn import spec_tokens
from .reference_turn_cycles import round_free_images, round_request, round_tools


def dialog_usage_refused(response, upstream, marks, refusal):
    if response.status_code not in (400, 422):
        return False
    body = upstream.json_body(response)
    detail = body.get("detail")
    if isinstance(detail, list):
        return usage_detail(detail, marks)
    words = upstream.message(response, body=body) if body else response.text[:300]
    return bool(words and refusal.search(words))


def dialog_stream_offer(task, rounds, web, native):
    if task.tools and not task._web_on():
        task.tools = []
    extra = web(task.tools) + (task.mcp.specs if task.mcp else [])
    builtin = [] if task.builtin_off else native(task)
    return rounds.offer(task, extra, builtin)


def dialog_stream_tools(task, offer, calls, text, ending):
    continuing = task.recovery == "continue"
    task._recovery(None)
    if offer and not calls:
        cleaned, calls = task._fallback_calls(text, ending)
        if calls:
            task.answer.replace_tail(len(text), cleaned)
            text, task.fresh = cleaned, True
            task.put("replace", {"text": task.content})
            task._save()
    return continuing, calls, text, round_tools(task, offer, calls, ending)


def dialog_part_begin(task, title, total, ordinary, now):
    step, tool, event = turn_part_start(task, title, total, ordinary)
    task._step(step)
    task.fresh = True
    task.put("tool", tool)
    task.put("part", event)
    started = now()
    return step, started, (task.messages, task.seen, task.spec_size, task.part_deadline)


def dialog_part_request(task, rounds, maximum, specs_for, api_id, local):
    if task.tools and not task._web_on():
        task.tools = []
    specs = specs_for(task) if rounds < maximum else []
    task.spec_size = spec_tokens(specs, task.ratio)
    payload = round_request(task, specs, api_id(task.conn, "chat", task.model), local, False, None)
    return specs, payload


def dialog_part_decision(task, specs, calls, text, ending, chat, local):
    if ending is chat.BUSY:
        return "release" if round_free_images(task, local) else "wait", None, calls, text
    if ending is chat.TOO_LONG:
        return "stop", chat.PARAM_TOO_BIG if task._answer_limit_too_big() else chat.TOO_LONG_WORDS, calls, text
    if specs and not calls:
        cleaned, parsed = task._fallback_calls(text, ending)
        calls = offered_calls(specs, parsed)
        if calls:
            text = cleaned
    if specs and calls and ending not in (None, "length"):
        return "tools", None, calls, text
    return "stop", chat.CUT_OFF if ending is None else None, calls, text


def dialog_cancelled_stream(task, interrupted, finish, ended):
    status = "error" if task.shutdown else "stopped"
    thought, metrics = task.thought_out(), task.metrics()
    content = task.content + (interrupted if task.shutdown else "")
    if finish(task.message_id, task.chat_id, content, status, *thought, **metrics):
        task.put("done", ended(status, thought[1], metrics))


def dialog_gateway_status(task, response, routed, silent, part, send_usage, handlers):
    refusal, forget, failure, usage_refused = handlers
    own = refusal(response) if routed else None
    if routed and own is None and not (silent or part):
        task._cleaner_request(response)
    if own is not None:
        if response.status_code == 404 and own[0] == "chat":
            forget(task.conn, "chat", task.chat_id)
            task.cleaner_chat = None
        return "cleaner"
    if response.status_code == 503 and task._card_gateway() and not failure(response):
        return "busy"
    if send_usage and usage_refused(response):
        return "usage"
    return "bad" if response.status_code == 400 else "other"
