"""Эталон встроенных инструментов хода, фрагментов навыков и планирования пересказа."""
import json
import re

from .reference_document_request import INVALID_XML, document_formats, document_names, document_title
from .reference_knowledge_view import knowledge_snippets


def reply_markdown(text):
    return INVALID_XML.sub("�", text).strip()


def reply_documents(request, filename, formats):
    requested = document_formats(request)
    names = document_names(request)
    default = document_title(filename)
    selected = [(kind, names.get(kind, default)) for kind in dict.fromkeys(formats) if kind in requested]
    return selected, requested.difference(formats)


def reply_documents_step(names, missing):
    text = "Под ответом доступны вложения: " + ", ".join(names)
    if missing:
        text += ". Для завершения запроса подготовь ещё: " + ", ".join(sorted(missing))
    return {"kind": "document", "documents": len(names), "text": text}


def project_commands(text, names):
    match = re.match(r"\s*/?([a-z_]+)(?:\s|$)", text)
    return {match[1]} if match and match[1] in names else set()


def job_tool_request(action, args):
    limit = args.get("limit", 10)
    ident = args.get("id") if action == "job_status" else ""
    if type(limit) is not int or not 1 <= limit <= 50 or not isinstance(ident, str) or action == "job_status" and not ident:
        raise ValueError
    return limit, ident


def job_tool_rows(items):
    return [{k: row.get(k) for k in ("id", "section", "state", "started", "finished")} for row in items]


def library_command(text, action, code, number):
    expected = text.strip().lstrip("/").split()
    return bool(isinstance(code, str) and re.fullmatch("[a-f0-9]{12}", code) and type(number) is int
                and expected[:3] == [action, code, str(number)])


def part_rejected(args, words, limit):
    title = (args or {}).get("title")
    return {"kind": "part", "title": title.strip()[:limit] if isinstance(title, str) else "",
            "state": "error", "error": words}


def knowledge_tool_result(query, hits, refs, nothing):
    return {"kind": "knowledge", "query": query, "found": len(hits),
            "sources": list(dict.fromkeys(h.doc_name for h in hits)), "hits": refs,
            "text": knowledge_snippets(hits, False, False) + "".join(f"Документ {h.doc_id} · часть {h.n}\n" for h in hits)
            if hits else nothing}


def skill_parts(raw):
    try:
        mark = json.loads(raw)
    except ValueError:
        return False
    return isinstance(mark, dict) and mark.get("parts") is True


def skill_prefix(row):
    if row is None:
        return None
    try:
        chars = int(json.loads(row["skill"])["chars"])
    except (ValueError, TypeError, KeyError):
        return None
    text = row["content"][:max(chars, 0)]
    return (row["id"], text) if text else None


def saved_summary(row, rows):
    if row is None or row["summary"] is None:
        return None
    n = next((i for i, r in enumerate(rows) if r["id"] == row["summary_upto"]), None)
    return None if n is None else (row["summary"], n)


def summary_fits(messages, limit, ratio, extra, reserve, tokens, threshold):
    from .reference import history_end, estimate_tokens
    end = history_end(messages)
    return (end > 1 and estimate_tokens([messages[0], *messages[end:]], ratio) + extra + tokens
            <= int((limit - reserve) * threshold))


def tool_positions(calls, start):
    positions = []
    for call in calls:
        positions.append(start)
        if call.name != "run_part":
            start += 1
    return positions


def answered_cache(cache, message, value, ttl, maximum):
    for key in [key for key, item in cache.items() if value[2] - item[2] >= ttl]:
        del cache[key]
    cache[message] = value
    if len(cache) > maximum:
        del cache[next(iter(cache))]
