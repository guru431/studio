"""Представление строк XLSX и значения кэша формул."""
import re


def _display(cell):
    from datetime import date
    value = cell.value
    if value is None:
        return ""
    fmt = (cell.number_format or "").split(";")[0].lower()
    if isinstance(value, date):
        if fmt in ("yyyy-mm-dd", "yyyy/mm/dd"):
            return value.strftime("%Y-%m-%d" if "-" in fmt else "%Y/%m/%d")
        return value.strftime("%d.%m.%Y %H:%M" if "h" in fmt else "%d.%m.%Y")
    if type(value) in (float, int):
        if re.fullmatch("0{2,64}", fmt):
            from decimal import Decimal, ROUND_HALF_UP
            rounded = int(Decimal(value).to_integral_value(rounding=ROUND_HALF_UP))
            return str(rounded).zfill(len(fmt) + (rounded < 0))
        spec = re.fullmatch(r"(?:#,##)?0(?:\.(0{1,15}))?(%?)", fmt)
        if spec:
            n = len(spec[1] or "")
            result = f"{value * (100 if spec[2] else 1):,.{n}f}"
            return result.replace(",", " " if "," in fmt else "").replace(".", ",") + spec[2]
    return str(value)


def excel_row(cells, formulas, title, budget, formatted):
    row = [cell.value for cell in cells]
    budget -= max(len(row), 1)
    if budget < 0:
        raise ValueError("больше 250 000 ячеек")
    if formulas is not None:
        missing = [c.coordinate for c, value in zip(next(formulas), row) if value is None and c.data_type == "f"]
        if missing:
            raise ValueError(f"{title} · {', '.join(missing[:10])}: пересчитайте формулы и сохраните книгу")
    if not any(c is not None for c in row):
        return budget, None
    return budget, [_display(c) for c in cells] if formatted else ["" if c is None else str(c) for c in row]


def sheet_text(rows, limit):
    def clean(s):
        return re.sub(r"[\r\n\t]+", " ", s) if limit is None else s
    return "\n".join(f"{clean(sheet)} [{n}] " + "\t".join(map(clean, row))
                     for sheet, n, row in rows if limit is None or n <= limit)
