"""Сообщения страницы, группировка вариантов и представление запроса Cleaner."""
import json

from .reference_content import public_step


def skill_mark(raw) -> "dict | None":
    """`messages.skill` строки: {name, chars, parts} или None (нет или испорчен)."""
    try:
        mark = json.loads(raw) if raw else None
    except ValueError:
        return None
    if (not isinstance(mark, dict) or not isinstance(mark.get("name"), str)
            or not isinstance(mark.get("chars"), int) or mark["chars"] < 0):
        return None
    return {"name": mark["name"], "chars": mark["chars"], "parts": bool(mark.get("parts"))}


def human_text(row) -> str:
    """То, что дописал человек: текст сообщения без текста навыка (`content[chars:]` без ведущей пустой строки)."""
    mark = skill_mark(row["skill"])
    if mark is None:
        return row["content"]
    rest = row["content"][mark["chars"]:]
    return rest[2:] if rest.startswith("\n\n") else rest


def with_variants(rows, out: list[dict]) -> list[dict]:
    """Выбранные сообщения для страницы; у ответа с вариантами (ответы ассистента после одного сообщения пользователя,
    невыбранные — `messages.unchosen`) — `variants`: все варианты по порядку, выбранный среди них."""
    shown, group = [], []

    def close():
        if len(group) > 1:
            variants = [dict(item) for _, item in group]
            for message, item in group:
                if not message["unchosen"]:
                    item["variants"] = variants
        group.clear()

    for message, item in zip(rows, out):
        if message["role"] == "user":
            close()
        else:
            group.append((message, item))
        if not message["unchosen"]:
            shown.append(item)
    close()
    return shown


def message_view(row, attachments, steps, pending, alive, live, scan_failed):
    content = live["content"] if live else row["content"]
    reasoning = live["reasoning"] if live else row["reasoning"]
    seconds = live["reasoning_sec"] if live else row["reasoning_sec"]
    error = None
    if not live and row["status"] == "error" and row["role"] == "assistant":
        error = row["error"] or (row["content"] if row["content"].startswith(scan_failed) else None)
        if error is not None and content == error:
            content = ""
    out = {"id": row["id"], "role": row["role"], "content": content,
           "cleaner_raw": row["cleaner_raw"],
           # ход ушёл через шлюз Cleaner: у Cleaner можно спросить, что получила модель (`messages.cleaner_request`)
           "cleaner_sent": bool(row["cleaner_request"]),
           "error": error,
           "status": row["status"], "via": row["via"], "model": row["model"], "created": row["created"],
           "live": alive,
           "attachments": attachments,
           "tools": [public_step(s) for s in steps], "reasoning": reasoning, "reasoning_sec": seconds,
           "ocr": live["ocr"] if live else None, "wait": live["wait"] if live else None,
           "card": live["card"] if live else None,
           "todo": json.loads(row["todo"]) if row["todo"] else None,   # план ответа (chat_tools.TODO_WRITE)
           # токены `{in, out, cached, reasoning}` (чего шлюз не назвал — ключа нет) и время ответа; у идущего — null
           "usage": json.loads(row["usage"]) if row["usage"] else None,
           "gen_ms": row["gen_ms"], "total_ms": row["total_ms"]}
    if row["status"] == "streaming":                 # продолжение после паузы: в строке — числа части до паузы
        out["usage"] = out["gen_ms"] = out["total_ms"] = None
    if row["applied_parameters"]:
        out["applied_parameters"] = json.loads(row["applied_parameters"])
    out["skill"] = skill_mark(row["skill"])          # навык в начале сообщения {name, chars, parts} или None
    if pending and row["id"] in pending:
        out["pending"] = pending[row["id"]]
    if live and live["recovery"]:
        out["recovery"] = live["recovery"]
    if live and live["turn_tokens"] is not None:
        out["turn_tokens"] = live["turn_tokens"]
    return out


def _text_of(value) -> str:
    return value if isinstance(value, str) else ""


def _hide_system(items: list[dict]) -> list[dict]:
    """Системная часть общего подключения — одной пометкой `hidden` (страница пишет её словами), остальное — как есть."""
    out: list[dict] = []
    for item in items:
        if item["role"] != "system":
            out.append(item)
        elif not (out and out[-1].get("hidden")):
            out.append({"role": "system", "content": "", "hidden": True})
    return out


def _sent_message(message: dict) -> dict:
    role = _text_of(message.get("role"))
    shown: dict[str, object] = {"role": role, "content": _text_of(message.get("content"))}
    if role == "assistant" and isinstance(message.get("tool_calls"), list):
        shown["tool_calls"] = message["tool_calls"]
    if role == "tool":
        shown.update({key: message[key] for key in ("tool_call_id", "name") if isinstance(message.get(key), str)})
    return shown


def cleaner_view(body, hide):
    items = body.get("messages") if isinstance(body.get("messages"), list) else []
    counts = body.get("counts") if isinstance(body.get("counts"), dict) else {}
    tools = body.get("tools")
    shown = [_sent_message(m) for m in items if isinstance(m, dict)]
    if hide:
        shown = _hide_system(shown)
    return {"messages": shown,
            "tools": tools if isinstance(tools, int) and not isinstance(tools, bool) else 0,
            "counts": {k: v for k, v in counts.items()
                       if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool)}}
