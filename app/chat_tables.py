"""Read-only decimal subtotals for small, complete CSV/TSV sources in this chat."""

import csv
import json

from studio_native import core


MAX_CHARS = 32_768
SPEC = core.chat_table_schema()


offered = core.chat_tables_available
sources = core.chat_table_sources


subtotal = core.chat_sheet_subtotal


call = core.chat_table_call


class InputError(ValueError):
    """Пояснение, которое можно показать пользователю."""


class DuplicateField(InputError):
    pass


_json = core.chat_sheet_json


# Apply an explicit patch to copies of unique rows and check decimal totals.
audit = core.chat_table_audit
