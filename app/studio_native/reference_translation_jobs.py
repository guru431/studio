"""Представление частей и параметры заданий перевода."""
import json
from itertools import groupby
import unicodedata


def translation_name(text, maximum):
    first = text.split("\n", 1)[0].strip()
    return first if len(first) <= maximum else first[:maximum].rstrip() + "…"


def translation_normalize(text):
    return unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n")).strip()


def translation_answer(answer, source, context):
    from .reference import unwrap_translation, without_echo
    return without_echo(unicodedata.normalize("NFC", unwrap_translation(answer, source).strip()), context)


def translation_languages(languages):
    return [{"code": code, "name": names[0]} for code, names in languages.items()]


def translation_target(source, target):
    if source != target:
        return target
    return "ru" if target == "en" else "en"


def translation_terms(glossary, text, stem):
    from .reference import glossary_indices
    pairs = list(glossary)
    keys = [term.strip().casefold() for term, _ in pairs]
    return [pairs[i] for i in glossary_indices(text.casefold(), keys, stem)]


def translation_glossary(pairs, tone, maximum):
    return {"tone": tone, "glossary": [{"term": t, "translation": v} for t, v in pairs], "max": maximum}


def translation_rows(tid, source, blocks, maximum):
    from .reference import split_translation
    if blocks is not None:
        rows = [(b["source"], "\n", json.dumps(b["box"])) for b in blocks]
    else:
        rows = [(c, sep, None) for c, sep in split_translation(source, maximum)] if source else []
    return [(tid, n, *row) for n, row in enumerate(rows, 1)]


def translation_parts(rows, repeat):
    if repeat:
        return [{"source": p["source"], "box": json.loads(p["box"])} for p in rows]
    return [{"n": p["n"], "sep": p["sep"], "box": json.loads(p["box"]) if p["box"] else None,
             "text": p["text"], "state": p["state"], "detail": p["detail"]}
            | ({"source": p["source"]} if p["source"] is not None else {}) for p in rows]


def translation_previews(parts, maximum):
    from .reference_reading import photo_heads
    return {tid: photo_heads(group, maximum) for tid, group in groupby(parts, lambda p: p["translation_id"])}


def translation_pairs(parts):
    pairs = []
    for p in parts:
        if p["state"] != "done":
            break
        pairs.append((p["source"] or "", p["text"] or ""))
    return pairs


def translation_context(previous, source, limit, count):
    from .reference import repeats, translation_tail
    if previous is None or repeats(previous["source"], source):
        return ""
    return translation_tail(previous["text"] or "", limit, count)


def translation_mcp(text, properties, arguments):
    from .reference import split_translation
    maximum = properties.get("text", {}).get("maxLength")
    pieces = split_translation(text, maximum) if type(maximum) is int and 0 < maximum < len(text) else [(text, "")]
    schema = properties.get("instructions", {})
    free = schema.get("type") == "string" and not schema.keys() & {"enum", "const", "pattern"}
    default = schema.get("default")
    user = arguments.get("instructions", default if isinstance(default, str) else "")
    if schema.get("type") == "string" and not isinstance(user, str):
        raise ValueError("Значение «instructions» должно быть строкой")
    return pieces, free, user


def translation_values(arguments, text, origin, lang, instructions, extra):
    values = {**arguments, "text": text, "source_lang": origin, "target_lang": lang,
              "source_language": origin, "target_language": lang}
    if extra:
        values["instructions"] = f"{instructions}\n\n{extra}" if instructions else extra
    return values
