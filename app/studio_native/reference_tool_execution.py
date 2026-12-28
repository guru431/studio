"""Эталон вызовов инструментов и продолжения после паузы."""
import math
import re

from .reference_conversation import resumed_calls


def turn_call_guard(task, call, key, kind, address, kinds, labels):
    gone, refused, confirmation = labels
    missing = next((where for saved, where in task.gone if call is saved), None)
    if missing is not None:
        server, tool = missing
        return {"kind": "mcp", "server": server, "tool": tool, "error": gone}
    remote = task.mcp.calls.get(call.name) if task.mcp else None
    if key in task.seen and not task._polls(call):
        return {"kind": "duplicate", "tool": remote[1] if remote else call.name}
    args_of, has_url = address
    if task.protected and has_url(args_of(call.arguments) or call.arguments):
        if remote:
            return {"kind": "mcp", "server": remote[2], "tool": remote[1], "error": refused}
        return {"kind": kinds.get(call.name, kind), "error": refused}
    if (task.part is not None and remote
            and (task.mcp.confirm_hint(call.name) or {}).get("confirm") is not None):
        return {"kind": "mcp", "server": remote[2], "tool": remote[1], "error": confirmation}


def turn_confirm_view(server, tool, arguments, hint):
    return {"server": server, "tool": tool, "arguments": arguments,
            "question": hint["confirm"]["message"], "options": [], "allow_text": False}


def turn_fit_builtin(name, step, fit):
    if step["kind"] in ("knowledge", "table") or name in {"list_files", "list_jobs", "job_status"}:
        fitted = fit(step)
        if step["kind"] == "table" and fitted.get("text") != step.get("text") and "error" not in fitted:
            return {"kind": "table", "error": "Сводка не помещается в контекст. Сузьте фильтр или число групп."}
        return fitted
    return step


def turn_record_call(step, seen, key):
    if "error" not in step and step["kind"] not in ("duplicate", "mcp"):
        seen.add(key)
    return step.pop("images", None)


def turn_image_name(step):
    return re.sub(r"[^\w.-]", "_", str(step.get("tool") or "mcp"))[:60]


def turn_resume_state(task, resume):
    task.rounds, task.seen = resume["rounds"], set(resume["seen"])
    task.parts, task.part_round = resume.get("parts", 0), resume.get("part_round", False)
    task.round_images = list(resume.get("images") or [])


def turn_resume_tools(task, resume, available, call_type):
    calls = []
    for ident, name, args, gone in resumed_calls(resume, available):
        call = call_type(ident, name, args)
        if gone is not None:
            task.gone.append((call, gone))
        calls.append(call)
    if resume["action"] == "run":
        task.confirmed = calls[0]
        target = resume["targets"].get(resume["call"]["name"], [])
        task.confirmed_contract = target[3] if len(target) > 3 else None
    return calls


def turn_parts_extend(task, total, ordinary):
    if not task.long:
        task.long = True
        if math.isfinite(task.deadline):
            task.deadline += total - ordinary


def turn_part_start(task, title, total, ordinary):
    task.parts += 1
    task.part_round = True
    turn_parts_extend(task, total, ordinary)
    n = task.parts
    step = {"kind": "part", "n": n, "title": title, "state": "running", "ms": 0, "text": ""}
    return step, {"kind": "part", "label": title}, {"n": n, "title": title, "state": "running"}


def turn_part_result(text, error, maximum, empty, fit):
    result = text.strip()[:maximum]
    if error is None and not result:
        error = empty
    elif error is None:
        fitted = fit({"kind": "part", "text": result})
        error, result = fitted.get("error"), fitted.get("text", "")
    return error, result


def turn_part_finish(step, result, error, seconds):
    step["ms"] = round(seconds * 1000)
    if error is None:
        step |= {"state": "done", "text": result}
    else:
        step |= {"state": "error", "error": error}
    return {"n": step["n"], "title": step["title"], "state": step["state"], "ms": step["ms"]}


def turn_part_error(parsed, task, maximum, errors):
    bad_args, duplicate, limit = errors
    if parsed is None:
        return bad_args
    if task.part_round:
        return duplicate
    if task.parts >= maximum:
        return limit.format(maximum)


def turn_memory_text(args, maximum):
    text = args.get("text")
    if isinstance(text, str) and 0 < len(text.strip()) <= maximum:
        return text


def turn_memory_refusal(empty, absent, missing):
    if empty:
        return {"kind": "memory", "action": "forget", "note": absent,
                "text": f"{absent} Сообщи, что удалять нечего, и не повторяй вызов."}
    return {"kind": "memory", "action": "forget", "note": missing,
            "text": (f"{missing} Повтори вызов только с точным номером нужной записи из блока памяти. "
                     "Если нужной записи там нет, сообщи, что ничего не удалено.")}
