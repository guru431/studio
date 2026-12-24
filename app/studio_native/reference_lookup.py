"""Поиск по маскированному тексту доступного документа."""
from datetime import date
import hashlib
import re

SHEET_ROW = re.compile(r"^(.+?) \[(\d+)] (.*)$")


def dated(line):
    from . import reference as core
    found = core.dated(line)
    return date(*found) if found else None


def relations(lines, term, hits):
    """Только исходные свидетельства, без предположений о связях людей."""
    from . import reference as core
    for i, _, _ in hits:
        yield core.record_context(lines[max(0, i-2):i+3], term)


def lookup_rows(name, text, body, maximum):
    from . import reference as core
    term = body.query.strip().casefold()
    subject = body.subject.strip().casefold()
    who = body.who.strip().casefold()
    folded = text.casefold() if term or subject or who else ""
    if body.mode in {"person", "connections"} and re.fullmatch(r"[а-яё-]{4,}(?:ский|цкий|ская|цкая)", term):
        term = term[:-2]
    if term or subject:
        combined = name.casefold() + "\n" + folded
        if term not in combined or subject not in combined:
            return
    if body.mode == "meetings" and who not in folded:
        return
    if body.mode in {"mentions", "person", "connections"}:
        total, hits = core.record_hits(text, folded, term, 3 if body.mode == "person" else maximum + 1)
        if body.mode == "mentions":
            for i, at, line in hits:
                sheet = SHEET_ROW.match(line) if name.lower().endswith(".xlsx") else None
                location = f"{sheet[1]} [{sheet[2]}]" if sheet else str(i + 1)
                yield {"text": line[max(0, at-300):at+500], "location": location, "key": i + 1}
        elif body.mode == "person":
            yield {"count": total, "candidates": core.namesakes(text, term), "text": "\n".join(line[:300] for _, _, line in hits) or name}
        else:
            candidates = core.namesakes(text, term)
            for item in relations(text.splitlines(), term, hits):
                yield dict(item, candidates=candidates)
        return
    people, objects = core.record_fields(text)
    if body.mode == "meetings" and people and who and not any(who in p.casefold() for p in people):
        return
    needle = term if body.line_only else ""
    for i, parts, line in core.record_dates(name, text, folded if who or needle else "",
                                            body.mode == "deadlines", who, needle):
        day = date(*parts)
        if (body.start and body.start > day) or (body.end and body.end < day):
            continue
        key = hashlib.sha256(f"{i}\n{line}".encode()).hexdigest()
        if body.mode == "meetings":
            yield {"date": day.isoformat(), "text": line[:1000], "key": key, "people": people[:30],
                   "objects": objects[:30], "approximate": not bool(dated(line)) or bool(re.search(
                       r"(?i)около|примерно|ориентир|приблиз", line))}
            if re.search(r"(?i)протокол|minutes", name + "\n" + text[:500]):
                break
        else:
            line_people, line_objects = core.record_fields(line)
            yield {"date": day.isoformat(), "text": line[:1000], "key": key,
                   "people": line_people or ([body.who] if who else []), "objects": line_objects or objects[:1]}
