"""Shared analysis of uploaded tables and the masked rows of indexed workbooks."""
from decimal import Decimal, InvalidOperation
import json
import re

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
    if not isinstance(filters, list) or len(filters) > 20:
        raise Error("укажите до 20 условий отбора")
    tests = []
    for item in filters:
        col = int(item["column"]) - 1
        op = item["op"]
        value = str(item["value"]).strip()
        if not 0 <= col < width or len(value) > 500:
            raise Error("проверьте столбец и значение фильтра")
        if op in ("eq", "ne", "contains", "not_contains"):
            tests.append((col, op, value.casefold()))
        elif op in ("number_gt", "number_gte", "number_lt", "number_lte", "date_from", "date_to"):
            target = core.table_day(value) if op.startswith("date") else number(value)
            if target is None:
                raise Error("проверьте число или дату фильтра")
            tests.append((col, op, target))
        else:
            raise Error("неизвестная операция фильтра")
    return tests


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


def selection(value, columns):
    keys = value if isinstance(value, list) else [value] if value else []
    if len(set(keys)) != len(keys) or not set(keys).issubset(columns):
        raise Error("проверьте заголовки столбцов")
    return keys


def aggregate(values, operation):
    try:
        return core.aggregate(values, operation, number)
    except ValueError as exc:
        raise Error(str(exc)) from None


def describe(columns, rows):
    return {"columns": columns, "rows": len(rows), "preview": [dict(zip(columns, r)) for r in rows[:10]],
            "stats": [statistics([r[i] for r in rows]) for i in range(len(columns))]}


def analyze(data, suffix, opts, inspect=False):
    sheet = str(opts.get("sheet", ""))
    if inspect and opts.get("all_sheets") and suffix not in (".csv", ".tsv"):
        from itertools import groupby
        reports = {}
        for title, group in groupby(office.sheet_rows(data, all_sheets=True, check_formulas=True), key=lambda r: r[0]):
            rows = [r for _, _, r in group]
            header = rows.pop(0)
            if (len(rows)+1)*len(header) > office.MAX_CELLS:
                raise Error("слишком большая таблица")
            body = [(r + [""] * max(0, len(header)-len(r))) for r in rows]
            reports[title] = describe(header, body)
        if not reports:
            raise Error("нет заполненных листов")
        return {"reports": reports}
    if suffix in (".csv", ".tsv"):
        rows = office.text_rows(documents._plain(data), opts.get("delimiter"))
        columns, rows = rows[0], rows[1:]
        if not all(columns) or len(set(columns)) != len(columns):
            raise Error("в первой строке нужны уникальные имена столбцов")
    else:
        columns, entries = office.table(data, sheet)
        rows = [list(row.values()) for row in entries]
    if (len(rows) + 1) * len(columns) > office.MAX_CELLS:
        raise Error("слишком большая таблица")
    before = len(rows)
    filters = opts.get("filters", [])
    tests = conditions(filters, len(columns))
    if tests:
        rows = [rows[i] for i in core.filter_rows(rows, tests, number)]
    if inspect:
        return describe(columns, rows)
    total = len(rows)
    skipped = 0
    examples = []
    groups = selection(opts.get("group"), columns)
    metrics = selection(opts.get("metric"), columns)
    agg = opts.get("agg") or ("sum" if metrics else "count")
    if agg not in ("sum", "count", "min", "max", "mean", "median") or (not metrics and agg != "count"):
        raise Error("выберите числовой столбец")
    if groups or metrics:
        positions = {key: i for i, key in enumerate(columns)}
        by = [positions[s] for s in groups]
        measures = [positions[s] for s in metrics]
        columns = groups + (metrics or ["Количество"])
        rows, skipped, examples = core.report_groups(rows, by, measures, agg, number)
    sort = opts.get("sort")
    if sort and sort not in columns:
        raise Error("проверьте столбец сортировки в итоговой таблице")
    if sort or groups:
        pos = columns.index(sort) if sort else len(groups)

        def order(row):
            value = row[pos]
            n = number(value)
            return (n is not None, n if n is not None else str(value).casefold())
        rows.sort(key=order, reverse=opts.get("order", "desc") == "desc")
    top = int(opts.get("top", 10))
    if top < 0:
        raise Error("укажите число строк от нуля")
    if top:
        rows = rows[:top]
    summary = {"columns": columns, "before": before, "rows": total, "skipped": skipped, "examples": examples,
               "preview": [[str(v) if v is not None else "" for v in row] for row in rows[:10]]}
    if opts.get("preview"):
        return summary
    chart = opts.get("chart", "bar" if groups else "")
    if chart not in ("bar", "pie", "line", ""):
        raise Error("неизвестный вид диаграммы")
    settings = [(key, json.dumps(opts[key], ensure_ascii=False)) for key in
                ("sheet", "filters", "group", "metric", "agg", "sort", "order", "top", "chart") if key in opts]
    settings.extend((key, json.dumps(summary[key], ensure_ascii=False)) for key in ("before", "rows", "skipped", "examples"))
    data = office.spreadsheet([columns, *rows], chart=chart, first_value=max(2, len(groups) + 1),
                              title="Результат", settings=settings)
    if opts.get("summary"):
        from file_tools import collection
        return {**collection([("report.xlsx", data)]), **summary}
    return data


def indexed(text, opts):
    sheets, records = core.sheet_rows(text, opts.sheet)
    if not 1 <= opts.sheet <= len(sheets):
        raise Error("выберите лист со строками")
    name = sheets[opts.sheet - 1]
    header = opts.header_row or records[0][0]
    columns = next((r for i, r in records if i == header), None)
    if not columns:
        raise Error("укажите номер строки заголовков")
    width = max(len(row) for _, row in records)
    columns = columns + [""] * (width - len(columns))
    result = {"sheets": sheets, "sheet": name, "columns": columns, "header_row": header}
    if opts.schema_only:
        return result
    tests = conditions(opts.filters, width)
    if opts.checks_columns:
        from openpyxl.utils import column_index_from_string
        if not re.fullmatch(r"[a-zA-Z]{1,3}:[a-zA-Z]{1,3}", opts.checks_columns):
            raise Error("укажите диапазон столбцов, например C:N")
        left, right = map(column_index_from_string, opts.checks_columns.split(":"))
        if not 1 <= left <= right <= width:
            raise Error("диапазон выходит за пределы листа")
    selected = [(i, values) for i, values in records if i > header]
    indices = core.filter_rows([v for _, v in selected], tests, number) if tests else range(len(selected))
    bounds = (left - 1, right) if opts.checks_columns else None
    col = opts.assignee_column - 1 if bounds and opts.assignee_column else None
    if col is not None and col >= width:
        raise Error("столбец исполнителя вне листа")
    result.update(core.sheet_page(selected, indices, min(opts.page, len(indices) + 1), bounds, col))
    return result
