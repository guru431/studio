"""Разбор выдачи источника векторов и представление результатов «Знаний»."""
import math
import re

from .reference_lookup import dated


def embedding_batch(data, expected, pack):
    if not isinstance(data, list) or len(data) != expected:
        raise ValueError("shape")
    try:
        ordered = sorted(data, key=lambda d: d["index"])
        return [pack(d["embedding"]) for d in ordered]
    except (KeyError, TypeError):
        raise ValueError("shape") from None


def rerank_scores(results, count):
    scores = [None] * count
    try:
        for item in results:
            index = item["index"]
            score = float(item["relevance_score"])
            if type(index) is not int or not 0 <= index < len(scores) or scores[index] is not None or not math.isfinite(score):
                raise ValueError("shape")
            scores[index] = score
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("shape") from None
    if any(s is None for s in scores):
        raise ValueError("shape")
    return scores


def hit_references(hits, attachments, digest):
    seen, out = set(), []
    for h in hits:
        if (h.doc_id, h.n) not in seen:
            seen.add((h.doc_id, h.n))
            att_id = attachments.get(h.doc_id)
            doc_id = h.doc_id if att_id is None else f"attachment:{att_id}:{digest(h.text)}"
            out.append({"doc": h.doc_name, "n": h.n, "id": doc_id})
    return out


def knowledge_dates(rows, docs, opts, uploaded):
    dates = {}
    for row in rows:
        name = docs[row["id"]]
        day = dated(name) or dated(row["intro"] or "") or uploaded(row["created"])
        if (opts.kind and not name.lower().endswith("." + opts.kind.lower().lstrip(".")) or
                opts.source.casefold() not in name.casefold() or opts.start and day < opts.start or opts.end and day > opts.end):
            continue
        dates[row["id"]] = day.isoformat()
    return dates


def knowledge_result(query, hits, view, dates, marked_page, nothing):
    from .reference import knowledge_text
    blocks = []
    for h, ref in zip(hits, view):
        ref["date"] = dates[h.doc_id]
        if h.doc_name.lower().endswith(".pdf"):
            page = marked_page(h.doc_id, h.n)
            marks = re.findall(r"\[стр\. (\d+)]", page[0]) if page else []
            if marks:
                ref["page"] = marks[0] if "[стр. " in h.text else marks[-1]
        blocks.append(f"Документ {h.doc_id} · часть {h.n} · {ref['date']} · стр. {ref.get('page','—')}\n" +
                      knowledge_text([(h.doc_name, h.n, h.text)], False))
    return {"kind": "knowledge", "query": query, "found": len(hits), "sources": list(dict.fromkeys(
            h.doc_name for h in hits)), "hits": view, "text": "\n".join(blocks) or nothing}
