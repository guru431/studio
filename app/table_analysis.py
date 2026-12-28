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
    def pack(files):
        from file_tools import collection
        return collection(files)

    return core.office_report(data, suffix, opts, inspect, office, documents, (number, pack))


def indexed(text, opts):
    try:
        return core.indexed_sheet(text, opts, number)
    except ValueError as exc:
        raise Error(str(exc)) from None
