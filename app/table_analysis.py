"""Shared analysis of uploaded tables and the masked rows of indexed workbooks."""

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
    try:
        rows = core.table_objects(text, delimiter, office.MAX_CELLS)
    except ValueError as exc:
        raise Error(str(exc)) from None
    return rows if rows is not None else office.text_rows(text, delimiter)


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
    values = (office.sheet_rows(data, sheet, check_formulas=True) if workbook
              else office.text_rows(documents._plain(data), opts.get("delimiter")))
    try:
        summary, output = core.table_output(values, workbook, opts, inspect, office.MAX_CELLS, number)
    except Error:
        raise
    except ValueError as exc:
        raise Error(str(exc)) from None
    if output is None:
        return summary
    data = office.spreadsheet(**output)
    if opts.get("summary"):
        from file_tools import collection
        return {**collection([("report.xlsx", data)]), **summary}
    return data


def indexed(text, opts):
    try:
        return core.indexed_sheet(text, opts, number)
    except ValueError as exc:
        raise Error(str(exc)) from None
