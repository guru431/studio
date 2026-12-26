"""Табличные отчёты без доступа к исходным документам."""
import re


def table_entries(rows, limit):
    if not rows:
        raise ValueError("пустой лист")
    header = [s.strip() for s in rows[0]]
    if not all(header) or len(set(header)) != len(header):
        raise ValueError("в первой строке нужны уникальные имена столбцов")
    if len(header) * len(rows) > limit:
        raise ValueError("слишком большая таблица")
    return header, [dict(zip(header, row + [""] * max(0, len(header) - len(row)))) for row in rows[1:]]


def table_conditions(filters, width, number):
    from . import reference as core
    if not isinstance(filters, list) or len(filters) > 20:
        raise ValueError("укажите до 20 условий отбора")
    tests = []
    for item in filters:
        try:
            if not isinstance(item, dict) or not {"column", "op", "value"} <= item.keys():
                raise ValueError
            col = int(item["column"]) - 1
        except (ValueError, TypeError, OverflowError):
            raise ValueError("проверьте столбец и значение фильтра") from None
        op = item["op"]
        value = str(item["value"]).strip()
        if not 0 <= col < width or len(value) > 500:
            raise ValueError("проверьте столбец и значение фильтра")
        if op in ("eq", "ne", "contains", "not_contains"):
            tests.append((col, op, value.casefold()))
        elif op in ("number_gt", "number_gte", "number_lt", "number_lte", "date_from", "date_to"):
            target = core.table_day(value) if op.startswith("date") else number(value)
            if target is None:
                raise ValueError("проверьте число или дату фильтра")
            tests.append((col, op, target))
        else:
            raise ValueError("неизвестная операция фильтра")
    return tests


def selection(value, columns):
    keys = value if isinstance(value, list) else [value] if value else []
    if len(set(keys)) != len(keys) or not set(keys).issubset(columns):
        raise ValueError("проверьте заголовки столбцов")
    return keys


def describe_table(columns, rows, number):
    from .reference import column_stats
    return {"columns": columns, "rows": len(rows), "preview": [dict(zip(columns, r)) for r in rows[:10]],
            "stats": [column_stats([r[i] for r in rows], number) for i in range(len(columns))]}


def table_report(columns, rows, opts, inspect, limit, number):
    from . import reference as core
    rows = rows.copy()
    if (len(rows) + 1) * len(columns) > limit:
        raise ValueError("слишком большая таблица")
    before = len(rows)
    filters = opts.get("filters", [])
    tests = table_conditions(filters, len(columns), number)
    if tests:
        rows = [rows[i] for i in core.filter_rows(rows, tests, number)]
    if inspect:
        return describe_table(columns, rows, number), None, "", 0
    total = len(rows)
    skipped = 0
    examples = []
    groups = selection(opts.get("group"), columns)
    metrics = selection(opts.get("metric"), columns)
    agg = opts.get("agg") or ("sum" if metrics else "count")
    if agg not in ("sum", "count", "min", "max", "mean", "median") or (not metrics and agg != "count"):
        raise ValueError("выберите числовой столбец")
    if groups or metrics:
        positions = {key: i for i, key in enumerate(columns)}
        by = [positions[s] for s in groups]
        measures = [positions[s] for s in metrics]
        columns = groups + (metrics or ["Количество"])
        rows, skipped, examples = core.report_groups(rows, by, measures, agg, number)
    sort = opts.get("sort")
    if sort and sort not in columns:
        raise ValueError("проверьте столбец сортировки в итоговой таблице")
    if sort or groups:
        pos = columns.index(sort) if sort else len(groups)

        def order(row):
            value = row[pos]
            n = number(value)
            return (n is not None, n if n is not None else str(value).casefold())
        rows.sort(key=order, reverse=opts.get("order", "desc") == "desc")
    top = int(opts.get("top", 10))
    if top < 0:
        raise ValueError("укажите число строк от нуля")
    if top:
        rows = rows[:top]
    summary = {"columns": columns, "before": before, "rows": total, "skipped": skipped, "examples": examples,
               "preview": [[str(v) if v is not None else "" for v in row] for row in rows[:10]]}
    if opts.get("preview"):
        return summary, None, "", 0
    chart = opts.get("chart", "bar" if groups else "")
    if chart not in ("bar", "pie", "line", ""):
        raise ValueError("неизвестный вид диаграммы")
    return summary, rows, chart, max(2, len(groups) + 1)


def indexed_sheet(text, opts, number):
    from . import reference as core
    sheets, records = core.sheet_rows(text, opts.sheet)
    if not 1 <= opts.sheet <= len(sheets) or not records:
        raise ValueError("выберите лист со строками")
    name = sheets[opts.sheet - 1]
    header = opts.header_row or records[0][0]
    columns = next((r for i, r in records if i == header), None)
    if not columns:
        raise ValueError("укажите номер строки заголовков")
    width = max(len(row) for _, row in records)
    columns = columns + [""] * (width - len(columns))
    result = {"sheets": sheets, "sheet": name, "columns": columns, "header_row": header}
    if opts.schema_only:
        return result
    tests = table_conditions(opts.filters, width, number)
    if opts.checks_columns:
        from openpyxl.utils import column_index_from_string
        if not re.fullmatch(r"[a-zA-Z]{1,3}:[a-zA-Z]{1,3}", opts.checks_columns):
            raise ValueError("укажите диапазон столбцов, например C:N")
        left, right = map(column_index_from_string, opts.checks_columns.split(":"))
        if not 1 <= left <= right <= width:
            raise ValueError("диапазон выходит за пределы листа")
    selected = [(i, values) for i, values in records if i > header]
    indices = core.filter_rows([v for _, v in selected], tests, number) if tests else range(len(selected))
    bounds = (left - 1, right) if opts.checks_columns else None
    col = opts.assignee_column - 1 if bounds and opts.assignee_column else None
    if col is not None and not 0 <= col < width:
        raise ValueError("столбец исполнителя вне листа")
    result.update(core.sheet_page(selected, indices, min(opts.page, len(indices) + 1), bounds, col))
    return result


def table_number(value):
    from decimal import Decimal, InvalidOperation
    try:
        n = Decimal(str(value).replace(" ", "").replace("\xa0", "").replace(",", "."))
        if n.is_finite() and abs(n.adjusted()) <= 300:
            return n
    except InvalidOperation:
        pass
    return None


def report_rows(data, workbook, limit):
    if not data:
        raise ValueError("пустой лист")
    if workbook:
        columns, entries = table_entries(data, limit)
        return columns, [list(row.values()) for row in entries]
    columns = data[0]
    if not all(columns) or len(set(columns)) != len(columns):
        raise ValueError("в первой строке нужны уникальные имена столбцов")
    return columns, data[1:]


def report_settings(opts, summary):
    import json
    settings = [(key, json.dumps(opts[key], ensure_ascii=False)) for key in
                ("sheet", "filters", "group", "metric", "agg", "sort", "order", "top", "chart") if key in opts]
    settings.extend((key, json.dumps(summary[key], ensure_ascii=False)) for key in ("before", "rows", "skipped", "examples"))
    return settings
