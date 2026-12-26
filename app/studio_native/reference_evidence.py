"""Отбор из доступных документов и выгрузка встреч и сроков."""
from datetime import date
import heapq
import html

from .reference_lookup import dated, lookup_rows


def join_chunks(rows, overlap):
    return "".join(text[overlap if n > 1 else 0:] for n, text in rows)


def record_table(items, meetings, english):
    rows = [["Date", "Knowledge base", "Source", "Text"] if english else ["Дата", "База знаний", "Источник", "Текст"]]
    rows[0].extend(["Attendees" if meetings else "Assignee", "Object"] if english else
                   ["Участники" if meetings else "Исполнитель", "Объект"])
    if not meetings:
        rows[0].append("Status" if english else "Статус")
    for item in items:
        row = [("≈ " if item.get("approximate") else "") + item.get("date", ""), item["base"], item["name"],
               item["text"], ", ".join(item["people"]), ", ".join(item["objects"])]
        if not meetings:
            states = ("Done", "Overdue", "Open") if english else ("Выполнено", "Просрочено", "В работе")
            row.append(states[0] if item["done"] else states[1] if item["overdue"] else states[2])
        rows.append(row)
    return rows


def record_html(rows, style):
    parts = ["<style>" + style + "</style><table>"]
    for i, row in enumerate(rows):
        tag = "th" if not i else "td"
        parts.append("<tr>" + "".join(f"<{tag}>{html.escape(v)}</{tag}>" for v in row) + "</tr>")
    parts.append("</table>")
    return "".join(parts)


def record_page(bases, body, today, done, read_text, maximum):
    total = pending = week = late = 0
    candidates = set()

    def matches():
        nonlocal total, pending, week, late
        for base in bases:
            if body.shared and not base["shared"]:
                continue
            if body.source.strip().casefold() not in base["name"].casefold():
                continue
            for doc in base["documents"]:
                if body.kind and not doc["name"].casefold().endswith("." + body.kind.lower().lstrip(".")):
                    continue
                text = read_text(doc["id"], doc["state"])
                if text is None:
                    pending += 1
                    continue
                if body.mode in ("mentions", "person", "connections"):
                    day = dated(doc["name"]) or dated(text[:500]) or doc["uploaded"]
                    if (body.start and body.start > day) or (body.end and body.end < day):
                        continue
                for item in lookup_rows(doc["name"], text, body, maximum):
                    if body.mode in ("mentions", "person", "connections"):
                        item["date"] = day.isoformat()
                        candidates.update(item.get("candidates", ()))
                    if total >= maximum:
                        raise OverflowError("Слишком много совпадений, уточните запрос")
                    if body.mode == "deadlines":
                        item.update(done=(doc["id"], item["key"]) in done, overdue=item["date"] < today,
                                    days=(date.fromisoformat(item["date"]) - date.fromisoformat(today)).days)
                        if not item["done"]:
                            week += 0 <= item["days"] <= 6
                            late += item["overdue"]
                        if ((body.status == "done" and not item["done"])
                                or (body.status in ("open", "overdue") and item["done"])
                                or (body.status == "overdue" and not item["overdue"])):
                            continue
                    total += 1
                    yield dict(item, id=doc["id"], name=doc["name"], base=base["name"])

    select = heapq.nlargest if body.mode in ("meetings", "person", "connections") or body.recent else heapq.nsmallest
    result = select(body.offset + body.limit, matches(), key=lambda i: (
        not body.stable_order and i.get("done", False), i.get("date", ""), i["name"], i["id"], i.get("key", "")))
    return {"items": result[body.offset:], "total": total, "week": week, "overdue": late, "pending": pending,
            "candidates": sorted(candidates)[:20]}
