"""Read-only decimal subtotals for small, complete CSV/TSV sources in this chat."""

import csv
import json

import state
from studio_native import core


MAX_CHARS = 32_768
SPEC = core.chat_table_schema()


def offered(task):
    return core.dialog_tables_offered(state.DB, task, MAX_CHARS)


def sources(task):
    return core.dialog_table_sources(state.DB, task, MAX_CHARS)


def subtotal(text, delimiter, column, groups, where, subtract=None):
    return core.chat_subtotal(text, delimiter, column, groups, where, subtract, csv.field_size_limit())


def call(task, args):
    return core.chat_table_call(task, args)


class InputError(ValueError):
    """Пояснение, которое можно показать пользователю."""


class DuplicateField(InputError):
    pass


def _json(text, field, line=1):
    return core.chat_table_json(text, field, line)


def audit(source, corrections, key, column, group, where, model):
    """Apply an explicit patch to copies of unique rows and check decimal totals."""
    return core.chat_table_review((source, corrections), (key, column, group), where, model)
