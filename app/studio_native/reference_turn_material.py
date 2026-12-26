"""Подготовка контекста и списка инструментов хода."""


def excerpt_guess(cut, own, block, guess):
    return dict.fromkeys(cut, guess), block + (guess if set(cut) - own else "")


def excerpt_actions(docs, cut):
    adopt, release = [], []
    for row in docs:
        if row["id"] in cut:
            adopt.append((row["id"], row["name"], row["text"]))
        else:
            release.append(row["id"])
    return adopt, release


def photo_ids(messages):
    return {p["media_id"] for m in messages if isinstance(m["content"], list) for p in m["content"] if "media_id" in p}


def photo_index(urls, refs):
    if refs is not None:
        refs.update({url: media_id for media_id, url in urls.items() if url})
    return sorted(m for m in urls if urls[m] is None)


def active_summary_id(stored, rows, upto):
    end = next((i for i, r in enumerate(rows) if r["id"] == upto), len(rows))
    if stored is None or stored[1] >= end:
        return None
    return rows[stored[1]]["id"]


def summary_error(detail, words, compacting, busy):
    if not isinstance(detail, dict):
        return None
    code = detail.get("code")
    message = words.get(code)
    if code == "busy" and detail.get("message") == compacting:
        message = busy
    return None if message is None else {**detail, "message": message}


def builtin_text(step, part_cut):
    if "error" not in step and step["kind"] == "part" and not step.get("text"):
        return part_cut
    return f"Ошибка инструмента: {step['error']}" if "error" in step else step["text"]


def builtin_specs(initial, native, enabled, extra):
    tools = list(initial)
    tools.extend(s for s in native if s["function"]["name"] in enabled)
    tools.extend(s for s in extra if s is not None)
    return tools


def unknown_tool(error, text):
    words = (error.get("message") if isinstance(error, dict) else "") or text
    return (isinstance(error, dict) and error.get("code") == -32602) or (
        isinstance(words, str) and "unknown tool" in words.lower())
