"""Схема исходной таблицы и точная разность с ответом модели."""
import re
from decimal import Decimal, localcontext

NUMBER = re.compile(r"[+-]?(?:[0-9]{1,24}(?:\.[0-9]{1,12})?|\.[0-9]{1,12})")


def subtotal_report(reader, header, column, groups, where, subtract):
    from .reference import subtotals

    filters = (where,) if subtract is None else (where, subtract)
    if (
        not header
        or len(set(header)) != len(header)
        or column not in header
        or not isinstance(groups, list)
        or len(groups) > 4
        or not all(isinstance(k, str) and k in header for k in groups)
        or len(set(groups)) != len(groups)
        or not all(isinstance(f, dict) and all(k in header and isinstance(v, str) for k, v in f.items())
                   for f in filters)
        or (subtract is not None and (not where or not subtract))
    ):
        raise ValueError("Проверьте имена столбцов, группы и условия отбора.")
    count, items, total = subtotals(reader, header, column, groups, where, subtract)
    return {
        "column": column,
        "group_by": groups,
        "where": where,
        **({"subtract": subtract} if subtract is not None else {}),
        "matched_rows": count,
        "groups": items,
        "total": total,
    }


def strict_records(rows):
    if any(not isinstance(row, dict) or not row or None in row or
           any(type(value) not in (str, int) for value in row.values()) for row in rows):
        raise ValueError
    return [{k: str(v) for k, v in row.items()} for row in rows]


def group_difference(groups, expected):
    if not isinstance(expected, dict) or not all(NUMBER.fullmatch(str(v)) for v in expected.values()):
        return None
    with localcontext() as ctx:
        ctx.prec = 48
        return {name: format(Decimal(groups.get(name, "0")) - Decimal(expected.get(name, 0)), "f")
                for name in sorted(groups.keys() | expected.keys())}
