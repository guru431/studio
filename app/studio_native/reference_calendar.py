"""Сроки и рабочие дни из данных двух источников."""
import re
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal


def relative_dates(action, when, today):
    value = when.strip().casefold()
    if action == "rates":
        if value not in ("сегодня", "завтра", "today", "tomorrow"):
            raise ValueError("Укажите «сегодня» или «завтра»")
        return today + timedelta(days=int(value in ("завтра", "tomorrow"))), None
    ru = "январь февраль март апрель май июнь июль август сентябрь октябрь ноябрь декабрь".split()
    en = "january february march april may june july august september october november december".split()
    parts = value.split()
    year = int(parts.pop()) if parts and re.fullmatch("[0-9]{4}", parts[-1]) else today.year
    if not 1 <= year <= 9999 or len(parts) > 1 or parts and parts[0] not in ru + en:
        raise ValueError("Укажите год или название месяца и год")
    if parts:
        month = (ru + en).index(parts[0]) % 12 + 1
        start = date(year, month, 1)
        end = date(year, month, monthrange(year, month)[1])
    else:
        start, end = date(year, 1, 1), date(year, 12, 31)
    return start, end


def calendar_days(first, calendars):
    days = {}
    years = range(first, first + len(calendars))
    for year, info in zip(years, calendars):
        if int(info["year"]) != year or {m["month"] for m in info["months"]} != set(range(1, 13)):
            raise ValueError("calendar_year")
        for month in info["months"]:
            for token in month["days"].split(","):
                day = re.fullmatch(r"([0-9]{1,2})(\*\+?|\+\*?)?", token.strip())
                if not day:
                    raise ValueError("calendar_day")
                days[date(year, month["month"], int(day[1]))] = 2 if "*" in token else 1
    return days


def day_codes(year, month, codes):
    if len(codes) != monthrange(year, month)[1] or set(codes) - set("0124"):
        raise ValueError("Неизвестный формат календаря")
    return {date(year, month, i): 1 if c in "14" else 2 for i, c in enumerate(codes, 1) if c != "0"}


def calendar_report(start, end, hours, days, source):
    dates = [start + timedelta(days=i) for i in range((end-start).days + 1)]
    work = [d for d in dates if days.get(d) != 1]
    short = [str(d) for d in work if days.get(d) == 2]
    months = []
    grouped = {}
    for day in dates:
        grouped.setdefault(day.strftime("%Y-%m"), []).append(days.get(day))
    for key, marked in grouped.items():
        count = len(marked) - marked.count(1)
        months.append({"month": key, "work": count, "off": marked.count(1), "short": marked.count(2),
                       "hours": float(Decimal(hours) * count / 5 - marked.count(2))})
    return {"source": source, "working_days": len(work), "hours": float(Decimal(hours) * len(work) / 5 - len(short)), "months": months,
            "short_days": short, "days_off": [str(d) for d in dates if days.get(d) == 1]}
