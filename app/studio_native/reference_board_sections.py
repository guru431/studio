"""Эталон объединения ленты и страницы истории заданий."""
from .reference_board_sources import board_history_rows, board_gallery, board_speech, board_answers
from .reference_job_board import job_scans, job_descriptions
from .reference_job_panels import job_panels
from .reference_job_activity import activity_page
from .reference_media_completion import media_details


def board_sections(db, uid, after, hidden, labels, sources, services, limits):
    states, cancel, models, titles, running = labels
    images, videos, transcripts, ocr, translate, speeches, chat = sources
    lock, push, active, card, item, clock = services
    terminal, limit, length, recent = limits

    def rows(table, columns="*", skip=("", ())):
        return board_history_rows(db, (table, columns), uid, running[table], terminal, skip, (after, limit))

    def panels(section, table, jobs, columns="*", skip=("", ())):
        going, done = rows(table, columns, skip)
        unread = push.unread_scans([r["id"] for r in done if r["state"] == "done"]) if section == "ocr" else ()
        return job_panels(section, going + done, jobs, (states, cancel[section], models), card, transcripts.waiting,
                          (unread, push.JOB_NOTICES["scans"][2]["ru"]))

    result = panels("photo", "images", images.JOBS)
    result += job_descriptions(uid, images.JOBS.values(), images.TEXT_KINDS, after, titles, states, cancel["photo"], card)
    result += panels("video", "videos", videos.TRANSFERS)
    result += board_gallery(db, uid, after, images.MCP_PHOTOS, videos.MCP_VIDEOS, active, cancel)
    result += panels("transcribe", "transcripts", transcripts.JOBS)
    skip = job_scans(lock.hidden_scans(uid, hidden), uid, ocr.SERVED)
    result += panels("ocr", "scans", ocr.JOBS, skip=skip)
    result += panels("translate", "translations", translate.JOBS, "id, name, state, detail, created, finished",
                     lock.hidden_translations(uid, hidden))
    columns = f"id, user_id, chat_id, created, queued, state, detail, finished, substr(text, 1, {length + 1}) AS text"
    going, done = rows("speeches", columns)
    result += board_speech(db, uid, going, done, length, clock() - recent, (speeches.JOBS, speeches.waiting, item))
    if "chat" not in hidden:
        result += board_answers(db, uid, after, chat.ANSWERED, chat.STREAMS, card)
    return result


def board_history_page(rows, queues, hidden, limit, uid, single, collect):
    page = activity_page(rows, queues, hidden, limit)
    if single:
        for item in page["items"]:
            collect(uid, item)
    return page


def board_history_details(rows, info):
    for row in rows:
        if row["section"] == "media":
            row.update(media_details(info))
