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


def offered(task):
    return core.dialog_tables_offered(state.DB, task, MAX_CHARS)


def sources(task):
    return core.dialog_table_sources(state.DB, task, MAX_CHARS)


def subtotal(text, delimiter, column, groups, where, subtract=None):
    return core.chat_subtotal(text, delimiter, column, groups, where, subtract, csv.field_size_limit())


def call(task, args):
    try:
        result = core.dialog_table_call(state.DB, task, args, MAX_CHARS, csv.field_size_limit())
    except (ValueError, csv.Error) as exc:
        return {"kind": "table", "error": str(exc)}
    if result is None:
        return {"kind": "table", "error": "Для этого вызова нужна одна видимая исходная таблица с указанным именем."}
    return result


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


def audit(source, corrections, key, column, group, where, model):
    """Apply an explicit patch to copies of unique rows and check decimal totals."""
    result = core.dialog_table_audit((source, corrections), (key, column, group), where, model, _json,
                                     csv.field_size_limit())
    if result is None:
        raise InputError("В ответе модели нужны группы и их числовые суммы.")
    return result
