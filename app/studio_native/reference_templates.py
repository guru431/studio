"""Шаблоны Word, имена документов слияния и сводка книги."""
from itertools import groupby
import re

from .reference_analysis import describe_table

FIELD = re.compile(r"{{\s*([^{}\n]+?)\s*}}")


def merge_rows(rows):
    header, *values = rows
    if not all(header) or len(set(header)) != len(header) or len(values) > 1000:
        raise ValueError("проверьте заголовки и число строк (до 1000)")
    return [dict(zip(header, row)) for row in values]


def merge_name(i, row, pattern):
    if not pattern:
        return f"{i:03}.docx"
    stem = FIELD.sub(lambda m: row[m[1].strip()], pattern)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip(". ")
    return (stem[:120] or f"{i:03}") + ".docx"


def template_edits(text, fields, found, preview):
    edits = []
    for m in FIELD.finditer(text):
        key = m[1].strip()
        found.add(key)
        if not preview and key in fields:
            edits.append((m.start(), m.end(), str(fields[key])))
    return edits


def template_values(text, required, preview):
    fields = {}
    duplicates = set()
    for line in re.split(r"\r?\n|;\s*(?=[^;:=\n]+=)", text):
        entry = re.match(r"^([^:=]+)[:=](.*)$", line)
        if entry:
            field, value = entry.groups()
            key = field.strip()
            if key in fields:
                duplicates.add(key)
            fields[key] = value.strip()
    missing = [key for key in required if not fields.get(key)]
    if preview:
        return {"fields": required, "missing": missing, "duplicates": sorted(duplicates)}
    if duplicates:
        raise ValueError("повторяются поля: " + ", ".join(sorted(duplicates)))
    if missing:
        raise ValueError("заполните поля: " + ", ".join(missing))
    return fields


def sheet_reports(data, maximum, number):
    reports = {}
    for title, group in groupby(data, key=lambda r: r[0]):
        rows = [r for _, _, r in group]
        header = rows.pop(0)
        if (len(rows)+1)*len(header) > maximum:
            raise ValueError("слишком большая таблица")
        body = [(r + [""] * max(0, len(header)-len(r))) for r in rows]
        reports[title] = describe_table(header, body, number)
    if not reports:
        raise ValueError("нет заполненных листов")
    return {"reports": reports}
