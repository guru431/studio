"""Shared analysis of uploaded tables and the masked rows of indexed workbooks."""
import json

import documents
import office_tools as office
from studio_native import core

Error = documents.DocumentError
number = core.table_number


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
    workbook = suffix not in (".csv", ".tsv")
    if workbook:
        values = [r for _, _, r in office.sheet_rows(data, sheet, check_formulas=True)]
    else:
        values = office.text_rows(documents._plain(data), opts.get("delimiter"))
    try:
        columns, rows = core.report_rows(values, workbook, office.MAX_CELLS)
        summary, rows, chart, first_value = core.table_report(columns, rows, opts, inspect, office.MAX_CELLS, number)
    except ValueError as exc:
        raise Error(str(exc)) from None
    if rows is None:
        return summary
    settings = core.report_settings(opts, summary)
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
