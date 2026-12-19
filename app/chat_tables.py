"""Read-only decimal subtotals for small, complete CSV/TSV sources in this chat."""

import ast
import csv
import io
import json
import re
from decimal import Decimal, localcontext
from html import escape

import state


MAX_CHARS = 32_768
NUMBER = re.compile(r"[+-]?(?:[0-9]{1,24}(?:\.[0-9]{1,12})?|\.[0-9]{1,12})")
SPEC = {
    "type": "function",
    "function": {
        "name": "sum_table",
        "description": (
            "Compute exact subtotals from an uploaded CSV or TSV visible in this chat. Pass group_by as an "
            "array of column names. For a net total, use where for rows to add and subtract for rows to "
            "deduct. Both filters use exact matches. With subtract, other statuses are excluded. An "
            "an unfiltered total includes every data row."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "filename": {"type": "string"},
                "column": {"type": "string"},
                "group_by": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
                "where": {"type": "object", "additionalProperties": {"type": "string"}},
                "subtract": {"type": "object", "additionalProperties": {"type": "string"},
                             "description": "Exact-match rows to deduct from the rows selected by where."},
            },
            "required": ["filename", "column"],
            "additionalProperties": False,
        },
    },
}


SELECTION = (
    " FROM attachments a JOIN messages m ON m.id=a.message_id JOIN chats c ON c.id=m.chat_id "
    "WHERE c.id=? AND c.user_id=? AND c.protected_used=0 AND a.user_id=c.user_id AND m.role='user' AND m.unchosen=0 "
    "AND m.status IN ('done','stopped') AND a.kind='document' AND a.source_transcript_id IS NULL AND a.cleaner_used=0 "
    "AND (lower(a.name) LIKE '%.csv' OR lower(a.name) LIKE '%.tsv') AND length(a.text) BETWEEN 1 AND ?"
)


def _restricted(task):
    conn = getattr(task, "conn", None)
    return (
        getattr(task, "protected", False)
        or getattr(task, "part", None) is not None
        or getattr(conn, "cleaner", False)
        or getattr(conn, "routed", False)
    )


def offered(task):
    if _restricted(task):
        return False
    if getattr(task, "estimating", False):
        return (
            task.pending_table
            or state.DB.execute(
                "SELECT 1" + SELECTION + " LIMIT 1", (task.chat_id, task.user_id, MAX_CHARS)
            ).fetchone()
            is not None
        )
    return bool(sources(task))


def sources(task):
    if _restricted(task):
        return {}
    visible = []
    for msg in getattr(task, "messages", ()):
        if msg["role"] == "user":
            content = msg["content"]
            parts = (
                [content]
                if isinstance(content, str)
                else [p["text"] for p in content if p.get("type") == "text"]
            )
            visible.extend(s for s in parts if "<document " in s)
    if not visible:
        return {}
    rows = state.DB.execute("SELECT a.name, a.text" + SELECTION, (task.chat_id, task.user_id, MAX_CHARS))
    result = {}
    for row in rows:
        name, text = row["name"], row["text"]
        block = f'<document name="{escape(name, quote=True)}">\n{text}\n</document>'
        if any(block in part for part in visible):
            # Two different visible versions sharing a filename are ambiguous.
            result[name] = text if name not in result or result[name] == text else None
    return {name: text for name, text in result.items() if text is not None}


def subtotal(text, delimiter, column, groups, where, subtract=None):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    header = next(reader, [])
    filters = (where,) if subtract is None else (where, subtract)
    if (
        not header
        or len(set(header)) != len(header)
        or column not in header
        or not isinstance(groups, list)
        or len(groups) > 4
        or not all(isinstance(k, str) and k in header for k in groups)
        or len(set(groups)) != len(groups)
        or not all(isinstance(f, dict) and all(k in header and isinstance(v, str) for k, v in f.items())
                   for f in filters)
        or (subtract is not None and (not where or not subtract))
    ):
        raise ValueError("Проверьте имена столбцов, группы и условия отбора.")
    sums, count = {}, 0
    with localcontext() as ctx:
        ctx.prec = 48  # 24 integer + 12 fractional digits and at most MAX_CHARS input rows.
        for line in reader:
            if not line:
                continue
            if len(line) != len(header):
                raise ValueError("В исходной таблице строка другой ширины.")
            row = dict(zip(header, line))
            added = all(row[k] == v for k, v in where.items())
            deducted = subtract is not None and all(row[k] == v for k, v in subtract.items())
            if added and deducted:
                raise ValueError("Проверьте имена столбцов, группы и условия отбора.")
            if not added and not deducted:
                continue
            value = row[column].strip()
            if not NUMBER.fullmatch(value):
                raise ValueError("В выбранном столбце есть значение, которое нельзя точно сложить.")
            key = tuple(row[k] for k in groups)
            amount = Decimal(value)
            sums[key] = sums.get(key, 0) + (-amount if deducted else amount)
            count += 1
            if len(sums) > 100:
                raise ValueError("Уточните фильтр: получилось больше 100 групп.")
        return {
            "column": column,
            "group_by": groups,
            "where": where,
            **({"subtract": subtract} if subtract is not None else {}),
            "matched_rows": count,
            "groups": [{"key": key, "sum": format(v, "f")} for key, v in sums.items()],
            "total": format(sum(sums.values(), Decimal(0)), "f"),
        }


def call(task, args):
    name = args.get("filename")
    text = sources(task).get(name) if isinstance(name, str) else None
    if text is None:
        return {
            "kind": "table",
            "error": "Для этого вызова нужна одна видимая исходная таблица с указанным именем.",
        }
    groups = args.get("group_by", [])
    if isinstance(groups, str):
        # Some providers send one column directly or serialize the whole list again.
        if len(groups) <= 512 and groups.strip().startswith("["):
            try:
                groups = ast.literal_eval(groups.strip())
            except (SyntaxError, ValueError):
                pass  # The normal type check reports an invalid group_by value.
        else:
            groups = [groups]
    try:
        result = subtotal(
            text,
            "\t" if name.lower().endswith(".tsv") else ",",
            args.get("column"),
            groups,
            args.get("where", {}),
            args.get("subtract"),
        )
    except (ValueError, csv.Error) as exc:
        return {"kind": "table", "error": str(exc)}
    return {"kind": "table", "text": json.dumps(result, ensure_ascii=False)}


class InputError(ValueError):
    """Пояснение, которое можно показать пользователю."""


class DuplicateField(InputError):
    pass


def _json(text, field, line=1):
    def unique(pairs):
        values = {}
        for key, value in pairs:
            if key in values:
                raise DuplicateField(f"{field}, строка {line}: повторяется поле {key!r}.")
            values[key] = value
        return values

    return json.loads(text, parse_float=str, object_pairs_hook=unique)


def _records(text, field):
    if not text.strip():
        return []
    if text.lstrip().startswith("{"):
        rows = [_json(line, field, n) for n, line in enumerate(text.splitlines(), 1) if line.strip()]
    else:
        reader = csv.DictReader(io.StringIO(text, newline=""), delimiter="\t" if "\t" in text.splitlines()[0] else ",",
                                strict=True)
        if len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError
        rows = list(reader)
    if any(not isinstance(row, dict) or not row or None in row or
           any(type(value) not in (str, int) for value in row.values()) for row in rows):
        raise ValueError
    return [{k: str(v) for k, v in row.items()} for row in rows]


def audit(source, corrections, key, column, group, where, model):
    """Apply an explicit patch to copies of unique rows and check decimal totals."""
    rows, updates = _records(source, "Исходные строки"), _records(corrections, "Поправки")
    if not rows:
        raise ValueError
    columns = list(rows[0])
    if not key:
        return {"columns": columns, "rows": rows}
    if not {key, column, group, *where}.issubset(columns) or len({key, column, group}) != 3:
        raise ValueError
    by_key, changes, duplicates, unknown = {}, [], set(), []
    for row in rows:
        if set(row) != set(columns) or not row[key]:
            raise ValueError
        if row[key] in by_key:
            duplicates.add(row[key])
        by_key[row[key]] = row
    seen = set()
    for patch in updates:
        if not patch.get(key) or not set(patch).issubset(columns):
            raise ValueError
        ident = patch[key]
        if ident in seen:
            duplicates.add(ident)
        seen.add(ident)
        if ident not in by_key:
            unknown.append(ident)
        elif ident not in duplicates:
            original = by_key[ident]
            changes.append({"id": ident, "before": original, "after": original | patch})
            by_key[ident] = original | patch
    result = {"changes": changes, "duplicates": sorted(duplicates), "unmatched": unknown}
    if duplicates or unknown:
        return result

    def totals(items):
        data = io.StringIO(newline="")
        writer = csv.DictWriter(data, fieldnames=columns)
        writer.writeheader()
        writer.writerows(items)
        report = subtotal(data.getvalue(), ",", column, [group], where)
        return {"groups": {g["key"][0]: g["sum"] for g in report["groups"]}, "total": report["total"],
                "matched_rows": report["matched_rows"], "total_rows": len(items)}

    def selected(items):
        return {row[key] for row in items if all(row[k] == v for k, v in where.items())}

    before, after = selected(rows), selected(by_key.values())
    result.update(before=totals(rows), after=totals(by_key.values()),
                  selection={"added": sorted(after - before), "removed": sorted(before - after)})
    if model:
        expected = _json(model, "Ответ модели")
        if not isinstance(expected, dict) or not all(NUMBER.fullmatch(str(v)) for v in expected.values()):
            raise InputError("В ответе модели нужны группы и их числовые суммы.")
        groups = result["after"]["groups"]
        with localcontext() as ctx:
            ctx.prec = 48
            result["difference"] = {name: format(Decimal(groups.get(name, "0")) - Decimal(expected.get(name, 0)), "f")
                                    for name in sorted(groups.keys() | expected.keys())}
    return result
