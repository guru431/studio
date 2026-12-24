"""Представление справочных данных. Доступ и сеть остаются у сервера."""
import json
import re
from decimal import Decimal

SIM = re.compile(r"(?i)(?:sim|icc)[_-]?(?:card)?[_-]?(?:no|num|number|id|serial)?")


def rate_codes(items, query, period):
    aliases = {"доллар": "USD", "доллары": "USD", "евро": "EUR", "юань": "CNY", "юани": "CNY",
               "фунт": "GBP", "иена": "JPY", "иены": "JPY", "йена": "JPY", "тенге": "KZT",
               "лира": "TRY", "франк": "CHF", "дирхам": "AED", "рупия": "INR", "белорусский рубль": "BYN"}
    aliases = {v.casefold(): code for code, v in items.items() if v} | aliases
    query = query.strip().casefold()
    if query in ("*", "все", "all") or (not query and not period):
        codes = list(items)
    elif not query:
        codes = [c for c in ("USD", "EUR", "CNY") if c in items]
    else:
        codes = list(dict.fromkeys(aliases.get(s, s.upper()) for s in re.split(r"\s*[,;]\s*", query)))
    if not codes or any(c not in items for c in codes):
        return []
    return codes


def rate_series(rows):
    result = {"rows": rows}
    if rows:
        values = [Decimal(r["rub"].replace(",", ".")) / r["nominal"] for r in rows]
        result.update(min=str(min(values)), max=str(max(values)), change=str(values[-1] - values[0]))
    return result


def statement_rows(data):
    def events(value):
        if isinstance(value, list):
            for item in value:
                yield from events(item)
        elif isinstance(value, dict):
            if "amount" in value or "type" in value and "date" in value:
                yield value
            else:
                for item in value.values():
                    yield from events(item)
    rows = list(events(data))
    if not rows:
        return []
    columns = list(dict.fromkeys(key for row in rows for key in row))
    return [columns, *[[json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
            for v in (row.get(k) for k in columns)] for row in rows]]


def masked_fields(value):
    def sensitive(key):
        return re.search("imsi|iccid", key, re.I) or SIM.fullmatch(key)

    if isinstance(value, list):
        return [masked_fields(v) for v in value]
    if isinstance(value, dict):
        paired = sensitive(str(value.get("name", "")))
        result = {}
        for key, v in value.items():
            hide = paired and key == "value" or sensitive(key)
            if SIM.fullmatch(key) and isinstance(v, (dict, list)):
                hide = False
            result[key] = "скрыто" if hide else masked_fields(v)
        return result
    return value


def archive_results(items):
    return [{"title": item.get("title", item["identifier"]),
                         "url": "https://archive.org/details/" + item["identifier"],
                         "torrent": "https://archive.org/download/{0}/{0}_archive.torrent".format(item["identifier"])}
                        for item in items if re.fullmatch(r"[\w.-]+", item["identifier"])]


def book_results(items, limit):
    return [{"title": item["title"], "authors": [a["name"] for a in item["authors"]],
                         "url": "https://www.gutenberg.org/ebooks/" + str(int(item["id"])), "id": int(item["id"])}
                        for item in items if "application/epub+zip" in item["formats"]][:limit]
