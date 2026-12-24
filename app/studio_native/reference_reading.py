"""Чтение абзацев Word, склейка токенов Markdown и частей перевода."""
import re

TERMS = re.compile(r"(?i)\b(?:форм[а-я]*\s+передач[а-я]*|калибр[а-я]*)\b")


def word_content(root, annotations, detailed, W):
    result, terms, targets = [], [], {}
    section = ""
    for p in root.iter(W+"p"):
        pieces = []
        for node in p.iter():
            tag = node.tag.removeprefix(W)
            if tag == "t":
                pieces.append(node.text or "")
            elif detailed:
                if tag == "delText":
                    pieces.append("[-" + (node.text or "") + "-]")
                elif tag == "ins":
                    pieces.append("[+]")
                elif tag in ("footnoteReference", "endnoteReference", "commentReference"):
                    key = tag.removesuffix("Reference")
                    ident = node.get(W+"id")
                    pieces.append(f" [{key} {ident} · {annotations.get((key, ident), '')}]")
                elif tag == "commentRangeStart":
                    pieces.append(f"[comment {node.get(W+'id')}]")
                elif tag == "instrText":
                    ref = re.search(r"\b(?:PAGE)?REF\s+([^\s\\]+)", node.text or "", re.I)
                    if ref:
                        pieces.append(f"[REF {ref[1]}]")
        text = "".join(pieces)
        style = p.find(f"{W}pPr/{W}pStyle")
        if style is not None and re.search(r"heading|заголовок", style.get(W+"val", ""), re.I):
            section = text[:120]
        if detailed:
            for mark in p.iter(W+"bookmarkStart"):
                targets[mark.get(W+"name")] = text[:200]
            if TERMS.search(text) and len(terms) < 100:
                terms.append(f"{section} · {text[:500]}")
        result.append(text)
    if detailed:
        result.extend(f"REF {key} → {text}" for key, text in targets.items() if key)
        if terms:
            result.extend(["\nТермины", *terms])
    return "\n".join(result)


def join_fragments(tokens):
    level = 0
    result = []
    parts = []
    for token in tokens:
        if token.nesting < 0:
            level -= 1
        token.level = level
        if token.nesting > 0:
            level += 1
        if token.type == "text":
            if not parts:
                result.append(token)
            parts.append(token.content)
        else:
            if parts:
                result[-1].content = "".join(parts)
                parts.clear()
            result.append(token)
    if parts:
        result[-1].content = "".join(parts)
    tokens[:] = result


def photo_heads(parts, maximum) -> "tuple[str | None, str | None]":
    """Начала снимка: кусок — один блок вывески, начало первого куска — лишь первая надпись. Блоков мало и они
    короткие — читаются целиком: исходник — все блоки, перевод — готовые до первого неготового (как `joined`)."""
    src, txt, ready = [], [], True
    for p in parts:
        src += [p["source"] or "", p["sep"]]
        ready = ready and p["state"] == "done"
        if ready:
            txt += [p["text"], p["sep"]]
    return "".join(src[:-1])[:maximum] or None, "".join(txt[:-1])[:maximum] or None


def joined_translation(parts):
    out = []
    for p in parts:
        if p["state"] != "done":
            break
        out += [p["text"], p["sep"]]
    return "".join(out[:-1])
