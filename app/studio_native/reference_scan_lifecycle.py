"""Проверки очереди, назначения и состояния страниц OCR."""
from urllib.parse import unquote

from .reference_pages import scan_attachment, scan_plan
from .reference_scan_jobs import document_integer, scan_layer_lines
from .reference_scan_pipeline import scan_page_ref
from .reference_scan_review import scan_wait


def scan_document_plan(scanned, maximum, limit, errors, error):
    try:
        text, pages = scan_plan(scanned, maximum)
    except ValueError:
        raise error(f"больше {maximum} страниц-сканов — распознайте его частями в разделе «Сканы»") from None
    if pages is not None:
        return None, pages
    if not text:
        raise error(errors[0])
    if len(text) > limit:
        raise error(errors[1])
    return text, None


def scan_excerpt(rows, marks, limit):
    mark = f"\n\n[текст скана обрезан: длиннее {limit:,} знаков]".replace(",", " ")
    return scan_attachment(rows, marks, limit, mark)


def scan_header(headers, key, error):
    if key not in headers:
        return None
    page = key.endswith("-page")
    value = document_integer(headers[key], 9 if page else 18)
    if value is not None:
        return value
    if page:
        raise error(422, {"code": "pages", "message": "Проверьте номера и диапазоны страниц PDF"})
    raise error(422, {"code": "connection", "message": "подключение недоступно"})


def document_model(headers):
    if "x-studio-model-encoded" in headers:
        return unquote(headers["x-studio-model-encoded"])
    return headers.get("x-studio-model")


def scan_file_pages(kind, files, selection, page_count, check_photo, error, messages):
    fmt, broken = messages
    if kind == "pdf":
        if len(files) != 1:
            raise error(fmt, 415)
        total = page_count(files[0][1])
        if total == 0:
            raise error(broken)
        return selection(total), []
    formats = []
    for _, data in files:
        try:
            formats.append(check_photo(data))
        except error as exc:
            if exc.status == 415:
                raise error(fmt, 415) from None
            raise
    return range(1, len(files)+1), formats


def scan_tiff_files(files, converted, pages, error, messages):
    if converted == "pixels":
        raise error(messages[0], 413)
    if converted == "size":
        raise error(messages[1], 413)
    files[:] = converted
    return pages, ["PNG"] * len(pages)


def scan_render_page(page, source, flow):
    index, photo = scan_page_ref(page, source)
    lines = scan_layer_lines(page, flow) if photo or index is not None else []
    return {"index": index, "lines": lines}, photo


def document_queue_limit(waiting, limit, translation, error):
    if waiting >= limit:
        suffix = "переводов — дождитесь их или остановите" if translation else "документов — дождитесь их или отмените"
        raise error(409, {"code": "busy", "message": f"в очереди уже {limit} {suffix}"})


def scan_terminal(row, terminal, error):
    if row is None:
        raise error(404, {"code": "gone", "message": "такого документа нет"})
    if row["state"] not in terminal:
        raise error(409, {"code": "running", "message": "документ ещё распознаётся"})


def scan_editable(page, error):
    if page is None:
        raise error(404, {"code": "gone", "message": "такой страницы нет"})
    if page["state"] not in ("done", "layer"):
        raise error(409, {"code": "page", "message": "править можно только страницу с текстом"})


def document_pause(job, waited, now, held, maximum):
    times = scan_wait(waited, now, held, maximum)
    previous = job.stage
    job.stage, job.stage_at = "жду карту", times[0]
    return previous, times


def document_cancel(id, job, state, message, translations):
    if state == "working" and job is not None:
        job.cancel = True
        table = "translations" if translations else "scans"
        return f"UPDATE {table} SET state = 'cancelling', detail = ? WHERE id = ?", (message, id)


def document_pending_tasks(runners, others):
    return [t for t in (*runners.values(), *others) if not t.done()]


def scan_runners_idle(runners, uid, settling):
    task = runners.get(uid)
    return (task is None or task.done()) and all(t.done() for t in settling)


def scan_leased(leased, uid):
    return any(conn.owner_id == uid for conn in leased.values())


def scan_release_answer(response, conn, leases, message, failure):
    if response.status_code == 200:
        leases.pop(conn.base_url, None)
        return {"state": "released", "message": "освобождена"}
    if response.status_code == 409:
        return {"state": "busy", "message": message(response) or "занята распознаванием"}
    return {"state": "error", "message": failure(response, conn)}
