"""Составление запроса к модели из уже выбранных сообщений."""
import json
from math import ceil

from .reference_chat import edit_content, merge_content
from .reference_content import tool_history


def refused_turns(rows, model, unsent, context, oversized_text):
    refused, asked = set(), []
    for row in rows:
        if row["role"] == "user":
            asked.append(row["id"])
            continue
        words = row["error"] or ""
        said = "" if row["content"] == words else row["content"]
        if (row["status"] == "error" and not said and model in (None, row["model"])
                and not (words or row["content"]).startswith(tuple(unsent))):
            refused.update(asked)
            if oversized_text is not None and asked and words.startswith(context) and not json.loads(row["tools"] or "[]"):
                oversized_text.add(asked[-1])
        asked = []
    return refused


def sent_documents(rows, atts, upto, refused):
    out = []
    for row in rows:
        if row["role"] == "user" and row["status"] in ("done", "stopped") and row["id"] not in refused:
            out += [a for a in atts.get(row["id"], []) if a["kind"] == "document" and a["text"]]
        if row["id"] == upto:
            break
    return out


def excerpt_candidates(docs, edge, ratio):
    sizes = {a["id"]: ceil(len(a["text"]) / ratio) for a in docs}
    return sorted((i for i, n in sizes.items() if n > edge), key=lambda i: sizes[i], reverse=True)


def user_content(text, atts, excerpts, document):
    docs = "".join(document(a, excerpts.get(a["id"]) if excerpts else None) for a in atts if a["kind"] == "document")
    pics = [a for a in atts if a["kind"] == "image"]
    if not pics:
        return docs + text
    return [{"type": "text", "text": docs + text}] + [{"type": "image_url", "media_id": a["media_id"]} for a in pics]


def _prefix(block, content):
    return edit_content(content, block, True)


def compose_history(rows, atts, upto, refusal, head, edits, formatters):
    refused, oversized_text, REFUSED = refusal
    replacement, excerpts = edits
    document, for_history = formatters

    def _content(text, files, cuts=None):
        return user_content(text, files, cuts, document)

    out, sources = [], []
    for n, row in enumerate(rows):
        if head is not None and n <= head[1]:
            continue                                   # пересказано (`chats.summary`)
        if row["status"] in ("done", "stopped"):
            if row["role"] == "user":
                if row["id"] == upto and replacement is not None:
                    content = _content(replacement[0], replacement[1], excerpts)
                elif row["id"] in refused:
                    marks = "".join(REFUSED.format(a["name"]) + "\n" for a in atts.get(row["id"], []))
                    text = ("[Предыдущий запрос превысил окно контекста и не был обработан.]"
                            if row["id"] in oversized_text else row["content"])
                    content = _content(marks + text, [])
                else:
                    content = _content(row["content"], atts.get(row["id"], []), excerpts)
                if out and out[-1]["role"] == "user":
                    out[-1]["content"] = merge_content(out[-1]["content"], content)
                    sources[-1].append(row["id"])
                else:
                    out.append({"role": "user", "content": content})
                    sources.append([row["id"]])
            else:
                # заметка (`note`, урезанный список MCP) модели не нужна — у неё нет и текста
                steps = [s for s in json.loads(row["tools"] or "[]") if "note" not in s]
                # шаги внутри части (`part`) — нет: её итог идёт шагом самой части (chat_parts)
                steps = [s for s in steps if "part" not in s]
                # автоматический блок знаний (`auto`) — только источники под ответом: модель получила его в ходе
                steps = [s for s in steps if not s.get("auto")]
                if steps and out and out[-1]["role"] == "user":
                    out[-1]["content"] = _prefix(tool_history(steps, for_history), out[-1]["content"])
                    if not row["content"]:
                        sources[-1].append(row["id"])
                if row["content"]:
                    out.append({"role": "assistant", "content": row["content"]})
                    sources.append([row["id"]])
        if row["id"] == upto:
            break
    if head is not None:                               # после цикла — снаружи блоков <web>
        if out and out[0]["role"] == "user":
            out[0]["content"] = _prefix(head[0], out[0]["content"])
        else:
            out.insert(0, {"role": "user", "content": head[0]})
            sources.insert(0, [rows[head[1]]["id"]])
    return out, sources


def _without(content, text):
    return edit_content(content, text, False)


def summary_turns(turns, ids, applied, skill):
    turns, seed, held = list(turns), "", None
    if applied is not None and turns:
        stripped = _without(turns[0]["content"], applied[0])
        if stripped != turns[0]["content"]:
            turns[0] = {**turns[0], "content": stripped}
            seed, held = applied[1], applied[3]
    if skill is not None and held is not None and skill[0] == held[0]:
        return turns, seed, held[1]                    # навык шапки — всё ещё последний: дословно в новой шапке
    out = False
    if skill is not None:
        for j, t in enumerate(turns):
            if skill[0] not in ids[j]:
                continue
            stripped = _without(t["content"], skill[1])
            if stripped != t["content"]:
                turns[j], out = {**t, "content": stripped}, True
                break
    if held is not None:                               # навык шапки больше не последний — его пересказывают
        turns.insert(0, {"role": "user", "content": held[1]})
    return turns, seed, skill[1] if out else None
