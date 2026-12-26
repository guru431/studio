"""Отбор и представление результатов из уже доступных строк поискового индекса."""
import unicodedata


def search_nfc(rows):
    return [(*tuple(row)[:7], unicodedata.normalize("NFC", row[7])) for row in rows
            if not unicodedata.is_normalized("NFC", row[7])]


def search_page(found, shown, limit):
    rows = []
    for row in found:
        if row["section"] == "chat":
            if row["item"] in shown:
                continue
            shown.add(row["item"])
        rows.append(row)
        if len(rows) > limit:
            break
    return rows[:limit], len(rows) > limit


def search_groups(rows, column):
    grouped = {}
    for row in rows:
        grouped.setdefault(row["section"], []).append(row[column])
    return grouped


def _title(section: str, value: str | None, maximum: int) -> str:
    text = " ".join((value or "").split())
    if not text:
        return "Новый диалог" if section == "chat" else ""
    return text if len(text) <= maximum else text[:maximum].rstrip() + "…"


def _href(section: str, item: str, message: "str | None" = None) -> str:
    if section != "chat":
        return f"{section}?id={item}"
    return f"chat/{item}?m={message}" if message else f"chat/{item}"


def search_items(page, details, snippets, maximum):
    items = []
    for row in page:
        meta = details[row["doc"]]
        item = {"section": row["section"], "id": row["item"], "part": row["part"],
                "title": _title(row["section"], meta["title"], maximum), "snippet": snippets.get(row["doc"], ""),
                "model": row["model"], "created": row["created"],
                "href": _href(row["section"], row["item"], meta.get("message")), "attachment": meta.get("attachment")}
        thumbnail = meta.get("thumbnail")
        if thumbnail:
            item["thumbnail_id"] = thumbnail
        items.append(item)
    return items
