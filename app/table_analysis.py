"""Shared analysis of uploaded tables and the masked rows of indexed workbooks."""

import documents
import office_tools as office
from studio_native import core

Error = documents.DocumentError
number = core.table_number
conditions = core.table_filter_request
input_rows = core.table_input_rows
aggregate = core.table_aggregate_request
analyze = core.table_analysis_request
indexed = core.table_index_request


def statistics(values):
    return core.column_stats(values, number)
