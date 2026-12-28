"""Панель заданий, групповые сведения озвучки и активные карточки участников."""
import json

from .reference_history_queries import job_queries
from .reference_job_activity import activity_speech, activity_title
from .reference_photo import photo_text_jobs


def job_selection(table, columns, uid, running, terminal, hidden, page):
    after, limit = page
    sub, args = hidden
    active, done = job_queries(table, columns, len(running), len(terminal), sub)
    return (active, (uid, *running, *args)), (done, (uid, *terminal, after, *args, limit))


def job_scans(hidden, uid, served):
    closed, args = hidden
    query = f"SELECT id FROM scans WHERE user_id = ? AND {served}"
    return (f"{closed} UNION {query}" if closed else query, (*args, uid))


def job_descriptions(uid, jobs, kinds, after, titles, states, cancel, card):
    mine = (j for j in jobs if j.user_id == uid and j.kind in kinds)
    items = photo_text_jobs(mine, after, titles, states, cancel)
    for item in items:
        if item["finished"] is None:
            card(item, "photo", item["id"])
    return items


def job_cards(uid, hidden, cards, links, role):
    if "code" in hidden:
        return []
    result = []
    for (aid, pid, cid), card in cards.items():
        link = links.get(aid)
        if link and (link.user_id == uid or role(uid, aid, pid) == "editor"):
            result.append((aid, pid, cid, link.name, card["at"]))
    return result


def speech_headers(uid, groups, length, since):
    rooms = [row["chat_id"] for group in groups for _, row, _ in group if row["chat_id"] is not None]
    if rooms:
        return ("WITH rooms(id) AS (SELECT value FROM json_each(?1)) SELECT id,"
                " (SELECT substr(text, 1, ?2) FROM speeches WHERE user_id = ?3 AND chat_id = rooms.id"
                " AND deleted IS NULL ORDER BY created, rowid LIMIT 1),"
                " (SELECT detail FROM speeches WHERE user_id = ?3 AND chat_id = rooms.id AND state = 'error'"
                " AND finished >= ?4 AND deleted IS NULL ORDER BY finished DESC LIMIT 1) FROM rooms",
                (json.dumps(rooms), length + 1, uid, since))


def speech_panels(groups, headers, jobs, waiting, item, length):
    titles = {cid: (text, failure) for cid, text, failure in headers}
    out = []
    for finished, group in enumerate(groups):
        for key, row, started in group:
            title, failure = titles.get(row["chat_id"], (None, None))
            title = activity_title(row["text"] if title is None else title, length)
            if not finished and (job := jobs.get(row["id"])) is not None:
                detail = job.stage
            elif not finished and row["state"] == "queued":
                detail = waiting(row)
            else:
                detail = row["detail"]
            panel = item("speech", row, detail, title)
            failed = {"detail": failure} if finished and row["state"] == "done" and failure is not None else None
            activity_speech(panel, key, started, failed)
            out.append(panel)
    return out
