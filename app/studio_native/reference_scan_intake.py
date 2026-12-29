"""Входные файлы и постановка сканов в очередь."""
from .reference_document_flows import scan_retry_engine
from .reference_scan_jobs import scan_waiting
from .reference_scan_lifecycle import scan_tiff_files
from .reference_scan_pipeline import scan_tiff
from .reference_scans import scan_numbers


def document_stem(name):
    return name.rsplit(".", 1)[0]


def scan_selection(count, bounds, tiff, limit, error, messages):
    try:
        return scan_numbers(count, *bounds, tiff, limit)
    except ValueError as exc:
        raise error(messages[0] if str(exc) == "many" else messages[1].format(count), count) from None


def scan_tiff_input(files, bounds, render, maximum, error, messages):
    import io
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(files[0][1]), formats=("TIFF",)) as image:
            pages = scan_selection(image.n_frames, bounds, True, render.PAGES_MAX, error, messages)
            limits = render.image_upload.VIDEO_PIXELS, render.MAX_SIDE, maximum
            converted = scan_tiff(image, pages, files[0][0], limits, ImageOps.exif_transpose, render._png)
            return scan_tiff_files(files, converted, pages, render.ScanError, (render.PHOTO_TOO_BIG, messages[0]))
    except (OSError, EOFError, Image.DecompressionBombError):
        raise render.ScanError(render.BROKEN) from None


def scan_admit(uid, conn, source, attachment, operations, cleaner, queue):
    operations.check(uid)
    if source is None:
        cleaner.refuse_ocr(conn, attachment is not None and cleaner.attachment_routed(attachment))
    queue(uid)


def scan_track(jobs, job, sid, uid, engine, now, capture):
    conn, source = engine
    jobs[sid] = job(id=sid, user_id=uid, conn=conn, mcp_source=source, stage_at=now, epoch=capture(uid))


def scan_accept_upload(uid, engine, name, upload, alive, create, error):
    conn, model, source = engine
    numbers, saved, formats = upload
    if not all(alive(uid, mid) for mid in saved):
        raise error(409, {"code": "gone", "message": "файл удалён во время загрузки"})
    pages = scan_waiting(numbers, saved if formats else None)
    sid = create(uid, conn, model, name, origin="section", source_media_id=None if formats else saved[0],
                 pages=pages, mcp_source=source)
    return sid, len(pages)


def scan_retry_request(uid, sid, row, body, actions, error):
    source, again, retry = actions
    if scan_retry_engine(body, error):
        conn, model, mcp = source(uid, body.mcp, body.connection_id, body.model)
        if mcp or (conn.id, model) != (row["connection_id"], row["model"]):
            return again(uid, sid, conn, model, mcp_source=mcp), True
    retry(uid, sid, body.page)
    return sid, False


def scan_restore_lease(leased, uid, ident, get, error):
    try:
        conn = get(uid, ident, gate=False)
    except error:
        return
    leased[conn.base_url] = conn


def scan_finish_lease(leased, url, conn, scanning):
    if leased.get(url) is conn and not scanning():
        del leased[url]


def scan_layer_status(uid, sid, row, terminal, lines, failed):
    return {"ready": row["state"] in terminal and lines(uid, row) is None, "error": failed.get(sid)}
