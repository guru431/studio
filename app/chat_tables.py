"""Read-only decimal subtotals for small, complete CSV/TSV sources in this chat."""

import csv
import json

import state
from studio_native import core


MAX_CHARS = 32_768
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
    visible = core.table_documents(getattr(task, "messages", ()))
    if not visible:
        return {}
    rows = state.DB.execute("SELECT a.name, a.text" + SELECTION, (task.chat_id, task.user_id, MAX_CHARS))
    return core.visible_tables(visible, rows)


def subtotal(text, delimiter, column, groups, where, subtract=None):
    return core.chat_subtotal(text, delimiter, column, groups, where, subtract, csv.field_size_limit())


def call(task, args):
    name = args.get("filename")
    text = sources(task).get(name) if isinstance(name, str) else None
    if text is None:
        return {
            "kind": "table",
            "error": "Для этого вызова нужна одна видимая исходная таблица с указанным именем.",
        }
    groups = core.group_columns(args.get("group_by", []))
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
    return {"kind": "table", "text": core.json_encode(result, ensure_ascii=False)}


class InputError(ValueError):
    """Пояснение, которое можно показать пользователю."""


class DuplicateField(InputError):
    pass


def _json(text, field, line=1):
    try:
        return core.table_json(text)
    except (ValueError, RecursionError):
        # Диагностика повторов и ошибок синтаксиса учитывает номер строки исходной таблицы.
        pass

    def unique(pairs):
        return core.unique_pairs(pairs, field, line, DuplicateField)

    return json.loads(text, parse_float=str, object_pairs_hook=unique)


def _records(text, field):
    return core.review_records(text, field, _json, csv.field_size_limit())


def audit(source, corrections, key, column, group, where, model):
    """Apply an explicit patch to copies of unique rows and check decimal totals."""
    rows, updates = _records(source, "Исходные строки"), _records(corrections, "Поправки")
    result = core.review_table(rows, updates, key, column, group, where, model, _json)
    if result is None:
        raise InputError("В ответе модели нужны группы и их числовые суммы.")
    return result
