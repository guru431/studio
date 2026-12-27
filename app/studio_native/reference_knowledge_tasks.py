"""Подготовка индекса и выдержек из проверенных документов."""
import hashlib
from datetime import timedelta
import math


def knowledge_rows(doc_id, text, size, overlap):
    from .reference import chunks
    return [(doc_id, n, part) for n, part in enumerate(chunks(text, size, overlap), 1)]


def knowledge_complete(row, size, overlap):
    if row is None:
        return False
    chars, count, first, last = row
    expected = 1 + max(0, math.ceil((chars - size) / (size - overlap)))
    return first == 1 and last == count == expected


def knowledge_attached(row, n, digest, size, overlap):
    if row is None or n < 1 or not row["text"]:
        return None
    start = (n - 1) * (size - overlap)
    if n > 1 and start + overlap >= len(row["text"]):
        return None
    text = row["text"][start:start + size]
    if hashlib.sha256(text.encode("utf-8")).hexdigest() == digest:
        return {"doc": row["name"], "n": n, "text": text}


def knowledge_head(rows, doc_id, name, hit):
    return [hit(name, r["n"], r["text"], 0.0, doc_id) for r in rows]


def knowledge_embeds(texts, model, batch):
    return [{"model": model, "input": texts[i:i+batch]} for i in range(0, len(texts), batch)]


def knowledge_vectors(rows, vectors):
    return [(v, r["id"]) for v, r in zip(vectors, rows)]


def knowledge_rerank(found, src, cache):
    if src and src[0].get("rerank_model") and len(found) > 1 and not cache.get("down"):
        return [row["text"] for row, _ in found]


def lookup_name(mode, query):
    if not query.strip():
        if mode == "mentions":
            return "укажите слово или фразу"
        if mode in {"person", "connections"}:
            return "укажите фамилию"


def lookup_period(body, today):
    if body.mode == "deadlines" and body.days is not None and not body.start and not body.end:
        body.start = today - timedelta(days=30)
        body.end = today + timedelta(days=body.days)
    return not (body.start and body.end and body.start > body.end)


def lookup_uploads(bases, date_of):
    for base in bases:
        for doc in base["documents"]:
            doc["uploaded"] = date_of(doc["created"])


def deadline_keys(cache, pairs, maximum):
    for key in pairs:
        cache[key] = None
        if len(cache) > maximum:
            del cache[next(iter(cache))]


def knowledge_source(steps, step, n):
    item = steps[step] if isinstance(steps, list) and 0 <= step < len(steps) and isinstance(steps[step], dict) else {}
    hits = item.get("hits") if item.get("kind") == "knowledge" else None
    hit = hits[n] if isinstance(hits, list) and 0 <= n < len(hits) and isinstance(hits[n], dict) else {}
    doc_id, number = hit.get("id"), hit.get("n")
    return (doc_id, number) if isinstance(doc_id, str) and type(number) is int else None


def knowledge_title(text):
    return " ".join(text.split())
