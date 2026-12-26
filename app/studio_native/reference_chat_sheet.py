"""Эталон чтения исходной таблицы и проверки явных поправок."""
import csv
import io

from .reference_totals import subtotal_report, strict_records, group_difference


def chat_subtotal(text, delimiter, column, groups, where, subtract, limit):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    return subtotal_report(reader, next(reader, []), column, groups, where, subtract)


def unique_pairs(pairs, field, line, duplicate):
    values = {}
    for key, value in pairs:
        if key in values:
            raise duplicate(f"{field}, строка {line}: повторяется поле {key!r}.")
        values[key] = value
    return values


def review_records(text, field, parser, limit):
    if not text.strip():
        return []
    if text.lstrip().startswith("{"):
        rows = [parser(line, field, n) for n, line in enumerate(text.splitlines(), 1) if line.strip()]
    else:
        reader = csv.DictReader(io.StringIO(text, newline=""), delimiter="\t" if "\t" in text.splitlines()[0] else ",",
                                strict=True)
        if len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError
        rows = list(reader)
    return strict_records(rows)


def review_table(rows, updates, key, column, group, where, model, parser):
    from .reference import audit_rows
    if not rows:
        raise ValueError
    columns = list(rows[0])
    if not key:
        return {"columns": columns, "rows": rows}
    if not {key, column, group, *where}.issubset(columns) or len({key, column, group}) != 3:
        raise ValueError
    result = audit_rows(rows, updates, key, column, group, where)
    if result["duplicates"] or result["unmatched"]:
        return result
    if model:
        expected = parser(model, "Ответ модели")
        difference = group_difference(result["after"]["groups"], expected)
        if difference is None:
            return None
        result["difference"] = difference
    return result
