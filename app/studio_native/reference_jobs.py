"""Представление статусов, карточек и сводок заданий."""
import math
from math import isfinite


def job_window(now, seen, since, recent, maximum):
    window_start = now - recent
    if seen is not None and seen > 0 and isfinite(seen):
        window_start = max(now - maximum, min(window_start, seen))
    after = window_start if since is None else max(since, window_start)
    return window_start, after


def job_lists(items, chat, limit):
    running = sorted([i for i in items if i["finished"] is None] + chat, key=lambda i: i["started"], reverse=True)
    finished = sorted((i for i in items if i["finished"] is not None), key=lambda i: i["finished"], reverse=True)
    return running, finished[:limit]


def job_history(sections, workbench, offset, limit):
    items = []
    for section, rows in sections.items():
        for row in rows:
            items.append({"id": row["id"], "section": section, "state": row["state"],
                          "started": row["created"], "finished": row["finished"], "href": f"{section}?id={row['id']}"})
    items.extend(workbench)
    items.sort(key=lambda i: (i["finished"] is not None, -i["started"], i["id"]))
    return items[offset:offset+limit]


def gallery_jobs(rows, section, title, active, cancel):
    items = []
    for row in rows:
        finished = row["finished"]
        status = row["status"]
        item = {"section": section, "id": row["mcp_job_id"], "state": "running" if finished is None else
                {"completed": "done", "cancelled": "cancelled"}.get(status, "error"),
                "title": f"{title} · {row['model'] or row['tool']}", "started": row["created"], "finished": finished,
                "href": f"{section}?id={row['id']}", "detail": row["error"] or
                {"queued": "В очереди", "waiting_gpu": "Ожидает GPU", "running": "Генерирую",
                 "saving": "Сохраняю", "completed": "Готово", "cancelled": "Отменено"}.get(status, "Ошибка")}
        if status in active:
            item["cancel"] = cancel.format(row["id"])
        items.append(item)
    return items


def speech_jobs(going, done):
    def queued_at(row):
        return row["created"] if row["queued"] is None else row["queued"]

    chats: dict[str, list] = {}
    for row in going:
        chats.setdefault(row["chat_id"] or row["id"], []).append(row)
    running, finished = [], []
    for key, rows in chats.items():
        row = min(rows, key=lambda r: (r["state"] != "working", queued_at(r), r["id"]))
        running.append((key, row, min(queued_at(r) for r in rows)))
    for row in done:                                  # новые сверху: первая строка чата — его последняя запись
        key = row["chat_id"] or row["id"]
        if key in chats:
            continue
        chats[key] = [row]
        finished.append((key, row, queued_at(row)))
    return running, finished


def series_strengths(start: float, end: float, count: int) -> list[float]:
    """`count` сил поровну от start до end включительно, округлённые до 0.05 (целыми двадцатыми — как
    series.js на странице); повтор после округления — ValueError."""
    if count < 2:
        raise ValueError(count)
    steps = [math.floor((start + (end - start) * i / (count - 1)) * 20 + 0.5) for i in range(count)]
    if len(set(steps)) != count:
        raise ValueError(count)
    return [n / 20 for n in steps]


def _int(value, default):
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _text(value, default):
    return value if isinstance(value, str) and value.strip() else default


def video_update(row, body, active):
    status = body.get("status")
    seed = _int(body.get("seed"), row["seed"])
    progress = _int(body.get("progress"), row["progress"])
    limit = 99 if status == "completed" else 100
    return (status if status in active else row["state"],
            min(limit, max(0, progress)),
            _text(body.get("detail"), row["detail"]), _text(body.get("prompt"), row["prompt"]),
            _text(body.get("prompt_source"), row["prompt_source"]), seed, row["id"])
