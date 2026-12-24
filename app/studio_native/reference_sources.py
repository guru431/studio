"""Текст веб-страницы, идентификатор ролика и рамки перевода."""
import json
import re
from urllib.parse import parse_qs

_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_PATH_ID = re.compile(r"/(?:shorts|live|embed)/([A-Za-z0-9_-]{11})/?")


def youtube_path(host, path, query, hosts):
    if host == "youtu.be":
        m = re.fullmatch(r"/([A-Za-z0-9_-]{11})/?", path)
    elif host in hosts:
        if path.rstrip("/") == "/watch":
            v = (parse_qs(query).get("v") or [""])[0]
            return v if _ID.fullmatch(v) else None
        m = _PATH_ID.fullmatch(path)
    else:
        return None
    return m.group(1) if m else None


def web_table(raw):
    rows = [[" ".join(cell.split()).replace("|", r"\|") for cell in row] for row in raw if row]
    if rows:
        width = max(map(len, rows))
        if width * len(rows) > 100_000:
            raise ValueError("table")
        rows.insert(1, ["---"] * width)
        return "\n" + "\n".join("| " + " | ".join(r + [""] * (width-len(r))) + " |" for r in rows) + "\n"


def web_page_text(body):
    return "\n".join(line.strip() for line in re.sub(r"[^\S\n]+", " ", body).splitlines() if line.strip())


def prompt_additions(blocks, context, glossary, tone, glossary_format, context_format):
    from .reference import translation_untagged

    additions = []
    if tone:
        additions.append(tone)
    if blocks:
        additions.append(blocks)
    if glossary:
        pairs = "\n".join(json.dumps([translation_untagged(t, True), translation_untagged(v, True)], ensure_ascii=False)
                          for t, v in glossary)
        additions.append(glossary_format.format(pairs=pairs))
    context = translation_untagged(context, False).strip()
    if context:
        additions.append(context_format.format(context=context))
    return "\n".join(additions)
