"""Shared analysis of uploaded tables and the masked rows of indexed workbooks."""
from decimal import Decimal, InvalidOperation
import json

import documents
import office_tools as office
from studio_native import core

Error = documents.DocumentError


def number(value):
    try:
        n = Decimal(str(value).replace(" ", "").replace("\xa0", "").replace(",", "."))
        if n.is_finite() and abs(n.adjusted()) <= 300:
            return n
    except InvalidOperation:
        pass
    return None


def conditions(filters, width):
    try:
        return core.table_conditions(filters, width, number)
    except ValueError as exc:
        raise Error(str(exc)) from None


def input_rows(text, delimiter):
    if not text.lstrip().startswith("[") or delimiter:
        return office.text_rows(text, delimiter)
    try:
        items = json.loads(text)
    except ValueError:
        raise Error("проверьте массив JSON") from None
    try:
        return core.object_rows(items, office.MAX_CELLS)
    except ValueError as exc:
        raise Error(str(exc)) from None


def statistics(values):
    return core.column_stats(values, number)


def aggregate(values, operation):
    try:
        return core.aggregate(values, operation, number)
    except ValueError as exc:
        raise Error(str(exc)) from None


def analyze(data, suffix, opts, inspect=False):
    sheet = str(opts.get("sheet", ""))
    if inspect and opts.get("all_sheets") and suffix not in (".csv", ".tsv"):
        rows = office.sheet_rows(data, all_sheets=True, check_formulas=True)
        try:
            return core.sheet_reports(rows, office.MAX_CELLS, number)
        except Error:
            raise
        except ValueError as exc:
            raise Error(str(exc)) from None
    if suffix in (".csv", ".tsv"):
        rows = office.text_rows(documents._plain(data), opts.get("delimiter"))
        columns, rows = rows[0], rows[1:]
        if not all(columns) or len(set(columns)) != len(columns):
            raise Error("в первой строке нужны уникальные имена столбцов")
    else:
        columns, entries = office.table(data, sheet)
        rows = [list(row.values()) for row in entries]
    try:
        summary, rows, chart, first_value = core.table_report(columns, rows, opts, inspect, office.MAX_CELLS, number)
    except ValueError as exc:
        raise Error(str(exc)) from None
    if rows is None:
        return summary
    settings = [(key, json.dumps(opts[key], ensure_ascii=False)) for key in
                ("sheet", "filters", "group", "metric", "agg", "sort", "order", "top", "chart") if key in opts]
    settings.extend((key, json.dumps(summary[key], ensure_ascii=False)) for key in ("before", "rows", "skipped", "examples"))
    data = office.spreadsheet([summary["columns"], *rows], chart=chart, first_value=first_value,
                              title="Результат", settings=settings)
    if opts.get("summary"):
        from file_tools import collection
        return {**collection([("report.xlsx", data)]), **summary}
    return data


def indexed(text, opts):
    try:
        return core.indexed_sheet(text, opts, number)
    except ValueError as exc:
        raise Error(str(exc)) from None
