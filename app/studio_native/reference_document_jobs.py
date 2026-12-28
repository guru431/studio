"""Состояние сканов и переводов и выдержки, использованные в ходе."""
import json

from .reference_activity import scan_view, translation_view
from .reference_translation_io import scan_request


def scan_model(links, ident):
    link = next((item for item in links if item.connection.id == ident), None)
    if link is not None and link.models:
        return link.models[0]


def scan_payload(model, png, prompt, default, render, maximum, compact):
    from .reference import base64_text
    image = base64_text(png)
    instruction = (render("ocr") or prompt) if not compact and prompt == default else prompt
    return scan_request(model, image, instruction, maximum, compact)


def document_card(row, jobs, detail, public, done, previews):
    job = jobs.get(row["id"])
    stage = detail(job) if job is not None and row["state"] == "working" else row["detail"]
    if done is None:
        out = scan_view(row, stage)
    else:
        heads = row["source_head"], row["text_head"]
        if row["kind"] == "photo":
            heads = previews.get(row["id"], (None, None))
        out = translation_view(row, stage, heads, done)
    if row["mcp_source"]:
        out["mcp"] = public(row["mcp_source"])
    return out


def document_stop_tasks(uid, jobs, runners, lanes):
    if lanes:
        tasks = [t for (user, _), t in runners.items() if user == uid and not t.done()]
    else:
        task = runners.get(uid)
        tasks = [task] if task is not None and not task.done() else []
    if tasks:
        for job in jobs.values():
            if job.user_id == uid:
                job.stopped = True
    return tasks


def scan_users(rows, jobs):
    return {jobs[row["id"]].user_id for row in rows if row["id"] in jobs}


def scan_leases(leased):
    return json.dumps(sorted({(c.user_id, c.id) for c in leased.values()}))


def scan_page_change(sid, n, text, restore, incomplete, check_text):
    from .reference import ocr_warning
    if text is None:
        return None
    warning = check_text if ocr_warning(text) else None
    if restore:
        return ("UPDATE scan_pages SET text = recognized, recognized = NULL,"
                " detail = CASE WHEN detail IN (?, ?) THEN detail ELSE ? END WHERE scan_id = ? AND n = ?",
                [*incomplete, warning, sid, n])
    return ("UPDATE scan_pages SET text = ?, recognized = CASE WHEN coalesce(recognized, text) = ?"
            " THEN NULL ELSE coalesce(recognized, text) END, detail = CASE WHEN detail IN (?, ?) THEN detail"
            " ELSE ? END WHERE scan_id = ? AND n = ?", [text, text, *incomplete, warning, sid, n])


def scan_files(row, pages):
    return {row["source_media_id"], *(p["media_id"] for p in pages)} - {None}


def scan_to_chat(name, text, limit):
    if len(text) > limit:
        raise ValueError(f"текст длиннее {limit:,} знаков — в чат его не передать".replace(",", " "))
    return name.rsplit(".", 1)[0] + ".md", text.encode("utf-8")


def scan_attachment_view(ident, name, text, media_id, estimate):
    return {"id": ident, "kind": "document", "name": name, "chars": len(text), "media_id": media_id, "text": text,
            "tokens": estimate([{"role": "user", "content": text}])}


def translation_scan_stage(scan, sid, progress, failed, scanning):
    if scan is None:
        raise ValueError(f"{failed}: документ удалён")
    if scan["state"] in ("error", "cancelled"):
        raise ValueError(f"{failed}: {scan['detail']}")
    if scan["state"] != "done":
        done, pages = progress([sid])
        return f"{scanning} {min(done + 1, pages)} из {pages}" if pages else "распознаю"


def translation_work(row, layout, mcp, waiting):
    if not mcp and (row["kind"] == "photo" or layout):
        if row["name"].lower().endswith(".srt") and waiting and json.loads(waiting[0]["box"]).get("layout") == ".srt":
            return "subtitles"
        return "blocks"
    return "parts"


def translation_choices(source, target, auto, languages):
    return (source == auto or source in languages) and target in languages


def translation_scan_failure(count, total, unavailable, listed, partial):
    if count == total:
        return unavailable if listed is None else listed
    return partial.format(count, total) + (" — подключите «Сканы» в настройках" if listed is None else f"; {listed}")


class KnowledgeTurn:
    def __init__(self, limit):
        self.limit = limit
        self.out, self.history = {}, {}

    def prepare(self, att_id, row, own, head):
        from .reference_knowledge_view import knowledge_snippets
        if row is None:
            return None
        doc, name = row["id"], row["name"]
        if att_id in own:
            return {doc: name}
        self.history[doc] = name
        self.out[att_id] = knowledge_snippets(head(doc, name, self.limit), True, False)

    def attach(self, att_id, row, hits, found, head):
        from .reference_knowledge_view import knowledge_snippets
        if found is not None:
            found.extend(hits)
        rows = hits or head(row["id"], row["name"], self.limit)
        self.out[att_id] = knowledge_snippets(rows, True, False)

    def finish(self, blocked, found):
        from .reference_knowledge_view import knowledge_snippets
        if found is not None:
            found.extend(blocked)
        return self.out, knowledge_snippets(blocked, False, True)
