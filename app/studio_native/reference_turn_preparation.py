"""Единая проверка контекста ходов API и MCP, возобновление и вызовы инструментов."""
from .reference_turn_start import turn_budget_check
from .reference_dialog_turns import pending_resume_fields, turn_parameters
from .reference_turn_text import TurnText
from .reference_tool_execution import turn_call_guard


def turn_context_plan(source, target, state, budget, handlers, api):
    uid, chat, mid = source
    conn, model, protected = target
    system, scans, kinds = state
    knowledge, images, excerpts, summarize = handlers
    mcp = conn is None
    cleaner = not mcp and conn.cleaner
    kbs = not cleaner and not (mcp and scans) and bool(knowledge.chat_kbs(uid, chat))
    if scans:
        return set(), False, [], {}, None
    if cleaner:
        compose, maximum, _ = api
        cut, messages = set(), compose(chat, mid, model, maximum(conn))
        knowledge.release(knowledge.big_attachments(chat))
    else:
        cap = images(conn, model)
        options = {} if mcp else {"ratio": budget[1], "extra": budget[2]}
        cut, messages = excerpts(uid, chat, mid, model, cap, system, budget[0], kbs,
                                 vectors=knowledge.vectors_for(conn, protected=bool(protected)), **options)
    search = bool(cut) or kbs
    known = api[2](chat) if api is not None and kinds else {}
    wrapped, tokens = turn_budget_check(system, messages, conn, budget, mcp, summarize)
    if mcp:
        messages = [] if search else wrapped
    return cut, search, messages, known, tokens


def turn_resume_options(message, payload, response, row, target, handlers):
    conn, model, tool = target
    options, parameters = handlers
    thinking, reasoning = options(conn, model, row, tool)
    profile = parameters(conn, model) if conn is not None else {}
    sampling, params = turn_parameters(profile, row["sampling"], reasoning, False)
    resumed = pending_resume_fields(message, payload, *response)
    resumed.update(answer=TurnText(resumed.pop("content")), reasoning=TurnText(resumed["reasoning"]),
                   thinking=thinking, params=params, sampling=sampling)
    return resumed


def turn_prepare_call(task, calls, index, position, lookups, address, labels):
    call = calls[index]
    task.rest, task.index = calls[index + 1:], position
    kind = lookups[0].get(call.name, "unknown")
    key = task._seen_key(call)
    return kind, key, turn_call_guard(task, call, key, kind, address, lookups[1], labels)
