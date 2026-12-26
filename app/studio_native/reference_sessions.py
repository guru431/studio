"""Каталоги чатов моста и сборка активности."""
from .reference_events import PID, UUID
from .reference_workspace import event_time


def agent_chats(data, marks, pid, include_studio, access):
    found = data.get("items")
    complete = isinstance(found, list) and data.get("complete") is not False
    items, seen, drafts = [], set(), []
    for i in (found if isinstance(found, list) else []):
        # чат не UUID страница не откроет (422 на каждом маршруте), а кусок пути лёг бы в адрес её запроса
        if (not isinstance(i, dict) or not isinstance(i.get("chat"), str) or not UUID.fullmatch(i["chat"])
                or i["chat"] in seen):
            continue
        mark = marks.get(i["chat"])
        title = i.get("title")
        engine = i.get("engine", "claude")
        if engine not in access or (mark is not None and mark["engine"] == "studio" and not include_studio):
            continue
        seen.add(i["chat"])
        if mark is not None and mark["new_draft"]:
            drafts.append(i["chat"])
        items.append({"chat": i["chat"], "engine": mark["engine"] if mark is not None else engine,
                      "title": title if isinstance(title, str) else None,
                      "created": event_time(i.get("created")), "modified": event_time(i.get("modified")),
                      "origin": "studio" if i.get("tag") == "studio" or (mark is not None and mark["origin"] == "studio") else "other",
                      "state": mark["state"] if mark is not None else "open", "running": bool(i.get("running")),
                      "asking": bool(i.get("asking")),
                      **({"queue_paused": True} if i.get("running") and i.get("queue_paused") is True else {})})
    for chat, mark in marks.items():
        if mark["engine"] == "studio" and not include_studio:
            continue
        if chat not in seen and mark["project"] == pid and mark["state"] == "open":
            empty = mark["new_draft"] and complete
            items.append({"chat": chat, "engine": mark["engine"], "title": None, "created": mark["created"], "modified": mark["updated"],
                          "origin": mark["origin"], "state": mark["state"], "running": False, "asking": False,
                          **({"empty": True} if empty else {"unknown": True})})
    items.sort(key=lambda i: (i["state"] == "closed", -(i["modified"] or 0)))
    return {"items": items, **({"complete": False} if not complete else {})}, drafts


def agent_activity(data, hello, deepseek, opencode, unread):
    items = {}
    rows = data.get("items")
    for item in rows if isinstance(rows, list) else ():
        if (isinstance(item, dict) and isinstance(item.get("project"), str)
                and PID.fullmatch(item["project"]) and isinstance(item.get("chat"), str)
                and UUID.fullmatch(item["chat"]) and (item.get("running") or item.get("asking"))):
            clean = {k: v for k, v in item.items() if k != "queue_paused" or v is True}
            model = clean.pop("model", None)
            engine = clean.get("engine")
            pattern = deepseek if engine == "deepseek" else opencode
            if isinstance(model, str) and pattern.fullmatch(model):
                if engine in ("deepseek", "antigravity", "pi") and hello:
                    models = hello.get(engine, {}).get("models", [])
                    model = next((m["label"] for m in models if m["id"] == model), model)
                clean["model"] = model
            if type(clean.get("queue_count")) is not int or not 1 <= clean["queue_count"] <= 20:
                clean.pop("queue_count", None)
            if type(clean.get("queue_remaining")) not in (int, float) or not 0 <= clean["queue_remaining"] <= 3600:
                clean.pop("queue_remaining", None)
            items[item["chat"]] = {**clean, "running": True, "title": None}
    for row in unread:
        item = items.setdefault(row["chat"], {"project": row["project"], "chat": row["chat"],
                                             "running": False, "asking": False, "engine": "claude", "title": None})
        item.update(unread=True, attention=row["revision"], finished=row["finished"])
    return items


def activity_titles(items, project, rows, access):
    for session in rows:
        item = items.get(session.get("chat")) if isinstance(session, dict) else None
        if item is None or item["project"] != project:
            continue
        title = session.get("title")
        item["title"] = title[:500] if isinstance(title, str) else None
        if not item["running"] and session.get("engine") in access:
            item["engine"] = session["engine"]
