"""Текст запроса, сообщения для частей и продолжений, строки потока."""
import html
import unicodedata

from .reference_chat import merge_content
from .reference_mcp import clean_instructions


def sane_text(text: str) -> str:
    """Текст модели без одиночных суррогатов UTF-16 (`\\ud800` в JSON потока): SQLite такой не кодирует, и ответ
    навсегда остался бы `streaming`. Пара суррогатов — свой символ, одиночный — U+FFFD."""
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def sane_strings(obj: dict) -> dict:
    """`object_hook` разбора куска потока: строки объекта — `_sane`."""
    return {k: sane_text(v) if isinstance(v, str) else v for k, v in obj.items()}


def memory_lines(head, records, maximum, item_max, cut):
    lines = [head]
    left = maximum - len(head)
    for item in records:
        text = clean_instructions(unicodedata.normalize("NFC", item["text"]), item_max, cut)
        line = f"\n- [{item['id'][:8]}] {text}"
        if len(line) > left:
            break
        lines.append(line)
        left -= len(line)
    return "".join(lines) if len(lines) > 1 else ""


def part_arguments(args, title_max, task_max):
    title, task = (args or {}).get("title"), (args or {}).get("task")
    if (not isinstance(title, str) or not title.strip() or len(title) > title_max
            or not isinstance(task, str) or not task.strip() or len(task) > task_max):
        return None
    return title.strip(), task.strip()


def part_request(messages, steps, title, job, note, limit, cut):
    def excerpt(s):
        return s[:limit] + cut if len(s) > limit else s

    first = messages[0] if messages and messages[0]["role"] == "system" else None
    done = "".join(f'<done-part n="{s["n"]}" title="{html.escape(s["title"])}">\n{excerpt(s["text"])}\n'
                   f"</done-part>\n\n" for s in steps
                   if s.get("kind") == "part" and s.get("state") == "done" and "part" not in s and s.get("text"))
    asked = {"role": "user", "content": f'{note}\n\n{done}<part title="{html.escape(title)}">\n{job}\n</part>'}
    return [first, asked] if first is not None else [asked]


def continue_request(messages, partial, note):
    if partial:
        messages.append({"role": "assistant", "content": partial})
    if messages and messages[-1]["role"] == "user":
        last = messages[-1]
        messages[-1] = {**last, "content": merge_content(last["content"], note)}
    else:
        messages.append({"role": "user", "content": note})


def fit_result(step, budget, used, cost, ratio, cut, error):
    if used + cost <= budget:
        return step
    room = int((budget - used) * ratio) - len(cut)
    if room < 500:
        return {**{k: v for k, v in step.items() if k != "text"}, "error": error}
    return {**step, "text": step["text"][:room] + cut}


def tool_request(messages, web_note, mcp, unavailable, mcp_note, rules):
    if not messages or messages[0]["role"] != "system":
        return messages
    notes = []
    if web_note:
        notes.append(web_note)
    if mcp:
        if not web_note:
            notes.append(unavailable)
        notes.append(mcp_note)
    if rules:
        notes.append(rules)
    if not notes:
        return messages
    first = messages[0]
    return [{**first, "content": "\n\n".join([first["content"], *notes])}, *messages[1:]]
