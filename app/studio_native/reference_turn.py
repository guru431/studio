"""План выдержек и подготовка данных хода."""
from copy import deepcopy
import json
import math

from .reference_dialogs import skill_mark
from .reference_history import excerpt_candidates


def system_messages(system, messages):
    return [{"role": "system", "content": system}, *messages]


def spec_tokens(specs, ratio):
    return math.ceil(len(json.dumps(specs, ensure_ascii=False)) / ratio) if specs else 0


def excerpt_plan(docs, system, budget, guess, ratio, extra, inline):
    from .reference import estimate_tokens

    edge = inline if budget is None else min(inline, budget)
    big = excerpt_candidates(docs, edge, ratio)
    cut = set(big) if budget is None else set()
    messages = guess(cut)
    for att_id in big if budget is not None else ():
        if estimate_tokens(system_messages(system, messages), ratio) + extra <= budget:
            break
        cut.add(att_id)
        messages = guess(cut)
    return cut, messages


def skill_text(head, text):
    return head + "\n\n" + text if text.strip() else head


def skill_message(text, found, edit):
    if found is not None:
        mark = {"name": found["name"], "chars": len(found["text"]), "parts": found["parts"]}
        head = found["text"]
    else:
        mark = skill_mark(edit["skill"]) if edit is not None else None
        if mark is None:
            return None
        head = edit["content"][:mark["chars"]]
    return skill_text(head, text), json.dumps(mark, ensure_ascii=False)


def chat_layer(pages, limit):
    wanted = sum(scan for _, scan in pages)
    if wanted:
        return wanted, ""
    text = "\n\n".join(t for t, _ in pages if t)
    if len(text) > limit:
        raise ValueError("long")
    return 0, text


def knowledge_spec(base, bases, instructions):
    listed = "; ".join(f'{b["id"]} — {b["name"]}' for b in bases)
    if not listed:
        return base
    spec = deepcopy(base)
    spec["function"]["description"] += f" Базы: {listed}."
    if instructions:
        spec["function"]["description"] += "\n" + instructions
    return spec
