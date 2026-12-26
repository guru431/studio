"""Активные пользователи, ожидания и видимые строки истории заданий."""


def activity_users(users, photos, kinds, sessions, initiators, links, media_jobs, active):
    users = {row[0] for row in users}
    users.update(job.user_id for job in photos if job.kind in kinds and job.finished_at is None)
    users.update(link.acc.user_id for link in sessions if link.turns)
    for (aid, _, _chat), turn in initiators.items():
        if (link := links.get(aid)) is not None:
            users.add(link.user_id if turn.user_id is None else turn.user_id)
    users.update(job["owner"] for _, job, status in media_jobs if status["state"] in active)
    return users


def activity_waiting(uid, chats, cards, waiting, hide_owui, now, lifetime):
    found = []

    def add(section, href, title, started):
        found.append({"id": href, "section": section, "href": href, "title": title, "started": started})

    for cid, title, started in chats:
        add("chat", f"chat/{cid}", title or "", started)
    for aid, pid, cid, name, started in cards:
        add("code", f"code/{aid}/{pid}/{cid}", name, started)
    for key, (owner, started) in list(waiting.items()):
        aid, cid = key
        if now - started > lifetime:
            del waiting[key]
        elif owner == uid and not hide_owui:
            add("owui", f"owui/{aid}/{cid}", "Open WebUI", started)
    return sorted(found, key=lambda item: item["started"])


def activity_page(rows, queues, hidden, limit):
    visible = [row for row in rows[:limit] if row["section"] not in hidden]
    return {"items": visible, "more": len(rows) > limit,
            "queues": {k: v for k, v in queues.items() if k not in hidden}}


def activity_answers(answers, uid, after):
    return {mid: item for mid, item in answers.items() if item[0] == uid and item[2] >= after}


def activity_media(rows, ident, queues, states):
    tasks = [i for i in rows if not ident or i["id"] == ident]
    if queues is not None:
        active = list(states)
        queues["media"] = {key: active.count(key) for key in ("queued", "running")}
    return tasks


def activity_speech(item, key, started, failed):
    if failed:
        item.update(state="error", detail=failed["detail"])
    item.update(id=key, started=started)


def activity_title(text, limit):
    return text if len(text) <= limit else text[:limit].rstrip() + "…"
