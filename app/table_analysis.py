"""Shared analysis of uploaded tables and the masked rows of indexed workbooks."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
import math
import re
from statistics import median

import documents
import office_tools as office

Error = documents.DocumentError


def number(value):
    try:
        n = Decimal(str(value).replace(" ", "").replace("\xa0", "").replace(",", "."))
        if n.is_finite() and abs(n.adjusted()) <= 300:
            return n
    except InvalidOperation:
        pass
    return None


def day(value):
    text = str(value).strip().split(" ", 1)[0].split("T", 1)[0]
    for pattern in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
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
            tests.append((col, op, value.casefold(), lambda v: str(v).strip().casefold()))
        elif op in ("number_gt", "number_gte", "number_lt", "number_lte", "date_from", "date_to"):
            convert = day if op.startswith("date") else number
            target = convert(value)
            if target is None:
                raise Error("проверьте число или дату фильтра")
            tests.append((col, op, target, convert))
        else:
            raise Error("неизвестная операция фильтра")

    def match(row):
        for col, op, target, convert in tests:
            value = convert(row[col] if col < len(row) else "")
            if (value is None or (op == "eq" and value != target) or (op == "ne" and value == target)
                    or (op == "contains" and target not in value) or (op == "not_contains" and target in value)
                    or (op == "number_gt" and value <= target) or (op == "number_lt" and value >= target)
                    or (op in ("number_gte", "date_from") and value < target)
                    or (op in ("number_lte", "date_to") and value > target)):
                return False
        return True

    return match


def input_rows(text, delimiter):
    if not text.lstrip().startswith("[") or delimiter:
        return office.text_rows(text, delimiter)
    try:
        items = json.loads(text)
    except ValueError:
        raise Error("проверьте массив JSON") from None
    if not items or not all(isinstance(item, dict) for item in items):
        raise Error("нужен непустой массив объектов JSON")
    if any(isinstance(v, (list, dict)) or (isinstance(v, float) and not math.isfinite(v))
           for row in items for v in row.values()):
        raise Error("проверьте массив JSON")
    columns = list(dict.fromkeys(key for item in items for key in item))
    if not columns or (len(items) + 1) * len(columns) > office.MAX_CELLS:
        raise Error("проверьте размер таблицы")
    return [columns, *[[item.get(key) for key in columns] for item in items]]


def statistics(values):
    nonempty = [s for s in values if s is not None and str(s).strip()]
    result = {"missing": len(values) - len(nonempty), "type": "text"}
    if nonempty:
        numeric = [number(s) for s in nonempty]
        if None not in numeric:
            result.update(type="number", min=str(min(numeric)), max=str(max(numeric)),
                          mean=str(sum(numeric) / len(numeric)), median=str(median(numeric)), sum=str(sum(numeric)))
        elif day(nonempty[0]) and all(day(s) for s in nonempty):
            result["type"] = "date"
    return result


def selection(value, columns):
    keys = value if isinstance(value, list) else [value] if value else []
    if len(set(keys)) != len(keys) or not set(keys).issubset(columns):
        raise Error("проверьте заголовки столбцов")
    return keys


def aggregate(values, operation):
    if operation == "count":
        return len(values)
    nums = [number(value) for value in values if value is not None and str(value).strip()]
    if None in nums:
        raise Error("в выбранном столбце есть нечисловое значение")
    if operation == "sum":
        return sum(nums)
    if not nums:
        return None
    return {"mean": lambda ns: sum(ns) / len(ns), "median": median, "min": min, "max": max}[operation](nums)


def analyze(data, suffix, opts, inspect=False):
    sheet = str(opts.get("sheet", ""))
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
    filters = opts.get("filters", [])
    matches = conditions(filters, len(columns))
    rows = [r for r in rows if matches(r)]
    if inspect:
        return {"columns": columns, "rows": len(rows), "preview": [dict(zip(columns, r)) for r in rows[:10]],
                "stats": [statistics([r[i] for r in rows]) for i in range(len(columns))]}
    total = len(rows)
    groups = selection(opts.get("group"), columns)
    metrics = selection(opts.get("metric"), columns)
    agg = opts.get("agg") or ("sum" if metrics else "count")
    if agg not in ("sum", "count", "min", "max", "mean", "median") or (not metrics and agg != "count"):
        raise Error("выберите числовой столбец")
    if groups or metrics:
        positions = {key: i for i, key in enumerate(columns)}
        by = [positions[s] for s in groups]
        measures = [positions[s] for s in metrics]
        grouped = {}
        for row in rows:
            key = tuple(row[i] or "—" for i in by)
            grouped.setdefault(key, []).append(row)
        columns = groups + (metrics or ["Количество"])
        rows = []
        for key, part in grouped.items():
            totals = [aggregate([r[i] for r in part], agg) for i in measures]
            rows.append([*key, *(totals or [len(part)])])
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
    if opts.get("preview"):
        return {"columns": columns, "rows": total,
                "preview": [[str(v) if v is not None else "" for v in row] for row in rows[:10]]}
    chart = opts.get("chart", "bar" if groups else "")
    if chart not in ("bar", "pie", "line", ""):
        raise Error("неизвестный вид диаграммы")
    settings = [(key, json.dumps(opts[key], ensure_ascii=False)) for key in
                ("sheet", "filters", "group", "metric", "agg", "sort", "order", "top", "chart") if key in opts]
    return office.spreadsheet([columns, *rows], chart=chart, first_value=max(2, len(groups) + 1),
                              title="Результат", settings=settings)


def indexed(text, pattern, opts):
    sheets = {}
    for line in text.splitlines():
        if match := pattern.match(line):
            sheets.setdefault(match[1], []).append((int(match[2]), match[3].split("\t")))
    if not 1 <= opts.sheet <= len(sheets):
        raise Error("выберите лист со строками")
    name = list(sheets)[opts.sheet - 1]
    records = sheets[name]
    header = opts.header_row or records[0][0]
    columns = next((r for i, r in records if i == header), None)
    if not columns:
        raise Error("укажите номер строки заголовков")
    width = max(len(row) for _, row in records)
    columns = columns + [""] * (width - len(columns))
    result = {"sheets": list(sheets), "sheet": name, "columns": columns, "header_row": header}
    if opts.schema_only:
        return result
    matches = conditions(opts.filters, width)
    if opts.checks_columns:
        from openpyxl.utils import column_index_from_string
        if not re.fullmatch(r"[a-zA-Z]{1,3}:[a-zA-Z]{1,3}", opts.checks_columns):
            raise Error("укажите диапазон столбцов, например C:N")
        left, right = map(column_index_from_string, opts.checks_columns.split(":"))
        if not 1 <= left <= right <= width:
            raise Error("диапазон выходит за пределы листа")
    rows = []
    total = 0
    start = (opts.page - 1) * 50
    for i, values in records:
        if i <= header or not matches(values):
            continue
        if start <= total < start + 50:
            item = {"number": i, "cells": values}
            if opts.checks_columns:
                item["checks"] = sum(s.strip().casefold() in {"+", "1", "✓", "✔", "да", "yes", "x", "х", "true"}
                                     for s in values[left-1:right])
            rows.append(item)
        total += 1
    return dict(result, rows=rows, total=total)
