"""Эталон обработки событий, шагов и пауз ответа."""
import json


def chat_event(kind, data):
    if kind == "ping":
        return ": ping\n\n", False
    if kind == "delta":
        data = {"text": data}
    elif kind == "think":
        data = {"text": data} if data is not None else {}
    elif kind == "wait":
        data = data if data is not None else {}
    elif kind not in ("tool", "ocr", "replace", "cleaner", "pending", "todo", "recovery", "usage", "source", "part", "done"):
        kind, data = "error", {"message": data}
    return f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n", kind in ("done", "error")


def chat_step(steps, encoded, step, part):
    if part is not None:
        step = {**step, "text": "", "part": part}
    new = not any(s is step for s in steps)
    if new:
        steps.append(step)

    def encode(s):
        if s["kind"] == "mcp" and "tool" in s:
            s = s | {"sid": s.get("sid")}
        return json.dumps(s, ensure_ascii=False)

    if new and len(encoded) == len(steps) - 1:
        encoded.append(encode(step))
    else:
        encoded[:] = [encode(s) for s in steps]
    source = None
    if new and step["kind"] in ("search", "page", "youtube", "mcp", "knowledge") and not any(
            key in step for key in ("error", "refused", "waiting")):
        source = {key: step[key] for key in ("kind", "query", "url", "title", "server", "tool", "sources")
                  if key in step}
    return "[" + ", ".join(encoded) + "]", source


def chat_end(ending, calls, text, content, mcp, continuing):
    if mcp and not content.strip() and not text.strip() and ending != "length":
        return "empty"
    if ending is None:
        return "lost"
    if (calls or ending == "tool_calls") and ending != "length" and not text.strip():
        return "empty"
    if ending == "stop" and continuing and not text.strip():
        if not content.strip():
            return "empty"
        ending = "length"
    return "length" if ending == "length" else None


def chat_metrics(params, usage, generated, spent, elapsed):
    return {**({"applied_parameters": params} if params else {}),
            "usage": usage or None, "gen_ms": None if generated is None else round(generated * 1000),
            "total_ms": spent + round(elapsed * 1000)}


def token_report(previous, usage, reported):
    if "in" in usage and "out" in usage:
        total = sum(previous.get(key, 0) + usage[key] for key in ("in", "out"))
        if reported is None or total > reported:
            return total


def usage_detail(detail, marks):
    return bool(detail) and all(
        isinstance(item, dict) and item.get("type") in ("extra_forbidden", "value_error.extra")
        and isinstance(item.get("loc"), list) and any(mark in item["loc"] for mark in marks)
        for item in detail)


def dialog_marks(row, alive):
    busy = row["status"] == "streaming" and (row["via"] == "server" or alive(row))
    asking = bool(row["asking"])
    unread = (not asking and row["seen"] is not None and row["role"] == "assistant"
              and row["status"] != "streaming" and row["updated"] > row["seen"])
    return {"busy": busy, "asking": asking, "unread": unread}


def reminder_plan(intervals, muted, screen, sent, times, maximum):
    now, created, seen = times
    due, updates = set(), {}
    for digest, interval in intervals.items():
        count, last = sent.get(digest, (0, created))
        if digest in screen:
            updates[digest] = (count, now)
        elif interval and count < maximum and digest not in muted and now - max(last, seen) >= interval:
            due.add(digest)
            updates[digest] = (count + 1, now)
    return due, updates


def paused_turn(task, call, view, messages, target):
    rest = [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in task.rest]
    targets = {c.name: t for c in [call, *task.rest] if (t := target(task, c.name)) is not None}
    payload = {"messages": messages, "call": {"id": call.id, "name": call.name, "arguments": call.arguments},
               "rounds": task.rounds, "seen": sorted(task.seen), "steps": task.steps, "rest": rest, "index": task.index,
               "targets": targets, "view": view, "conn_id": task.conn.id if task.conn else None, "model": task.model}
    if task.mcp_model_sid is not None:
        payload.update(mcp_model_sid=task.mcp_model_sid, mcp_model_target=task.mcp_model_target)
    payload.update(parts=task.parts, part_round=task.part_round, images=task.round_images, history_end=task.history_end,
                   compacted=task.compacted, forced=task.forced)
    return payload


def paused_view(row, view, fields):
    show = {"memory_text": view["memory_text"]} if "memory_text" in view else {k: view.get(k) for k in fields}
    return {"id": row["id"], "kind": row["kind"], **show}
