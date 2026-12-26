"""Поля баз знаний, подготовка текста к индексации и выдача поиска."""
import re

_PASSWORD = re.compile(r"(?i)\b(пароль|password)([ \t]*[:=][ \t]*)([^\t\n\r]+)")


def knowledge_settings(previous, connection, embed, rerank):
    if connection is None:
        return None, False
    embed = embed.strip()
    if not embed:
        raise ValueError("укажите модель эмбеддингов")
    old = (previous or {}).get("connection_id"), (previous or {}).get("embed_model")
    return ({"connection_id": connection, "embed_model": embed, "rerank_model": (rerank or "").strip() or None},
            old != (connection, embed))


def knowledge_documents(rows):
    return [{"id": r["id"], "name": r["name"], "chars": r["chars"], "state": r["state"], "created": r["created"]}
            for r in rows]


def knowledge_base(row, documents, groups):
    out = {"id": row["id"], "name": row["name"], "shared": row["user_id"] is None, "created": row["created"],
           "documents": documents}
    if groups is not None:
        out["groups"] = [r[0] for r in groups]
    return out


def knowledge_visible(requested, rows):
    found = {r[0] for r in rows}
    return [k for k in dict.fromkeys(requested) if k in found]


def knowledge_pdf(pages):
    return "\n\n".join(f"[стр. {n}]\n{page}" for n, page in enumerate(pages, 1) if page)


def knowledge_mask(text, workbook):
    from .reference import mask_columns
    text, secrets = mask_columns(text) if workbook else (text, [])

    def replace(m):
        secrets.append(m[3])
        return f"{m[1]}{m[2]}⟦•••• {len(secrets)}⟧"

    return _PASSWORD.sub(replace, text), secrets


def knowledge_candidates(best, rows):
    rows = {r["id"]: r for r in rows}
    return [(rows[i], score) for i, score in best.items() if i in rows]


def knowledge_hits(found, scores, docs, limit, hit):
    if scores is not None:
        found = sorted(((row, score) for (row, _), score in zip(found, scores)), key=lambda x: x[1], reverse=True)
    return [hit(docs[row["doc_id"]], row["n"], row["text"], score, row["doc_id"]) for row, score in found[:limit]]


def knowledge_subset(hits, dates, limit, current):
    if limit is not None:
        hits = sorted(hits, key=lambda h: dates[h.doc_id], reverse=True)[:limit]
    return [h for h in hits if h.doc_id in current]


def knowledge_snippets(hits, excerpts, block):
    from .reference import knowledge_text
    text = knowledge_text([(h.doc_name, h.n, h.text) for h in hits], excerpts)
    return f"<knowledge>\n{text}</knowledge>\n\n" if block and text else text
