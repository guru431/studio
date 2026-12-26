"""Панель заданий из отобранных строк и текущих этапов."""
from .reference_panel import chat_job, history_job


def video_transfer(transfers, ident):
    transfer = transfers.get(ident)
    return {"transfer": dict(transfer), "detail": "Сохраняю в Studio", "progress": None} if transfer is not None else {}


def job_panels(section, rows, jobs, labels, card, waiting, scans):
    states, cancel, models = labels
    unread, notice = scans
    out = []
    for row in rows:
        ident = row["id"]
        job = jobs.get(ident)
        running = row["finished"] is None
        if section == "photo" and job is not None and running:
            detail = job.detail
        elif section == "transcribe" and job is not None and running:
            detail = job.stage
        elif section == "transcribe" and row["state"] == "queued":
            detail = waiting(row)
        elif section in ("ocr", "translate") and job is not None and row["state"] == "working":
            detail = job.stage
        else:
            detail = row["detail"]
        item = history_job(section, row, detail, states, cancel, models, "")
        if running:
            card(item, section, ident)
        if section == "photo" and job is not None:
            item["started"] = job.started
        elif section == "video":
            item.update(video_transfer(jobs, ident))
        elif section == "ocr" and item["state"] == "done" and ident in unread:
            item.update(state="error", detail=notice)
        out.append(item)
    return out


def chat_panels(rows, streams, answers, card):
    out = []
    for row in rows:
        ident = row["id"]
        if answers is None:
            live = streams.get(ident)
            item = chat_job(row, None, live is not None and bool(live.content))
            card(item, "chat", ident)
        else:
            item = chat_job(row, answers[ident], False)
        out.append(item)
    return out
