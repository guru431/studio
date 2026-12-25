"""Шаги подтверждения инструмента и вопроса."""
import json


def pending_arguments(args, rows, limit):
    return [[str(key)[:limit], (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))[:limit]]
            for key, value in list(args.items())[:rows]]


def question_step(view, answer, note, waiting):
    result = {"question": view["question"], "answer": answer}
    if note is not None:
        result["note"] = note
    return {"kind": "ask", "question": view["question"], "text": json.dumps(result, ensure_ascii=False),
            **({"waiting": True} if waiting else {})}


def pending_step(view, waiting, memory, words):
    if "memory_text" in view:
        out = {"kind": "memory", "action": "save", "text": memory}
    else:
        text = words.format(view["tool"], json.dumps(dict(view["arguments"]), ensure_ascii=False)) if waiting else words
        out = {"kind": "mcp", "server": view["server"], "tool": view["tool"], "text": text}
    out["waiting" if waiting else "refused"] = True
    return out


def expire_steps(steps):
    if not any(s.get("waiting") for s in steps):
        return None
    return [{k: v for k, v in s.items() if k != "waiting"} |
            ({"refused": True} if s["kind"] in ("mcp", "memory") else {})
            if s.get("waiting") else s for s in steps]
