"""Входные данные перевода, чтение PDF, повторы с сохранением ограничений исходника."""
from pathlib import PurePosixPath

from .reference_document_flows import translation_repeat_params
from .reference_document_jobs import translation_scan_failure
from .reference_history_sources import chain_visible_server
from .reference_layout_editor import translation_layer, translation_sources
from .reference_scan_intake import document_stem
from .reference_scan_pipeline import photo_reader
from .reference_translation_delivery import translation_body_kind
from .reference_translation_io import translation_metadata
from .reference_translation_jobs import translation_parts
from .reference_translation_pieces import translation_export
from .reference_translation_updates import translation_first_box, translation_repeat_source, translation_source_boxes


def translation_lane(kind):
    return "text" if kind == "text" else "file"


def translation_track(jobs, job, tid, uid, engine, ocr, now):
    conn, model, mcp = engine
    jobs[tid] = job(id=tid, user_id=uid, conn=conn, model=model, ocr_conn=ocr[0], ocr_model=ocr[1],
                    stage_at=now, mcp_source=mcp)


def translation_has_layout(db, tid):
    part = translation_first_box(db, tid)
    return bool(part and part[0] and '"layout"' in part[0])


def translation_mcp_fields(db, args, sid, settings):
    meta = translation_metadata(args, settings.AUTO, settings.LANGS, settings.TEXT_MAX, settings.normalize)
    return meta if meta is not None and chain_visible_server(db, sid) else None


def translation_read_plan(uid, name, suffixes, default, error, message):
    read_as = translation_body_kind(name, suffixes)
    if read_as is None:
        raise error(415, {"code": "format", "message": message})
    suffix, name = read_as
    if suffix != ".pdf":
        return "document", name, None
    reader = default(uid, "ocr")
    return "scan" if reader is not None and reader[0].proxied else "layer", name, reader


def translation_read_layer(layer, reader, unlisted, messages, error):
    wanted, text = translation_layer(layer)
    if wanted:
        listed = None if reader is None else unlisted(reader[0])
        words = translation_scan_failure(wanted, len(layer), messages[0], listed, messages[1])
        raise error(422, {"code": "scan", "message": words})
    return text


def translation_is_photo(data, render, error):
    try:
        render.check_photo(data)
    except render.ScanError as exc:
        if exc.status == 415:
            return False
        raise error(exc.status, {"code": "photo", "message": str(exc)}) from None
    return True


def translation_photo_reader(uid, gate, sections, messages, error):
    links = sections.links(uid, "ocr", gate=gate)
    try:
        reader = photo_reader(links, sections.default(uid, "ocr", links))
    except ValueError:
        raise error(409, {"code": "no_ocr", "message": messages[0]}) from None
    if reader is None or not reader[0].proxied:
        words = messages[1] if reader is None else sections.unlisted(reader[0])
        raise error(409, {"code": "no_ocr", "message": words})
    return reader


def translation_layout_mime(suffix, types):
    return "application/vnd.ms-excel.sheet.macroEnabled.12" if suffix == ".xlsm" else types[suffix]


def translation_source_text(source, blocks, maximum, error, too_long):
    if blocks is not None:
        source = translation_sources(blocks)
    if len(source) > maximum:
        raise error(422, {"code": "too_long", "message": too_long})
    return source


def translation_prior_input(db, tid, row, body, mcp, scanned, limits):
    scan_source, maximum, error, too_long = limits
    if scanned:
        source = translation_source_text(scan_source(row["scan_id"]), None, maximum, error, too_long)
        blocks = None
    elif row["has_source"]:
        source = translation_repeat_source(db, tid)
        blocks = translation_parts(translation_source_boxes(db, tid), True)
    else:
        return None
    return translation_repeat_params(row, body, mcp, source, blocks)


def translation_reader_access(uid, tid, row, conn, reader, policy, cleaner, error):
    trusted = policy.api_model_trusted(reader[0])
    if not trusted and policy.record("translations", uid, tid):
        raise error(409, {"code": "protected", "message": "Защищённый источник MCP"})
    policy.require_media(uid, trusted, row["source_media_id"])
    routed = conn is not None and (conn.routed or cleaner.dialog_routed(uid, conn.id))
    cleaner.refuse_ocr(reader[0], bool(row["cleaner_used"]) or routed)


def translation_download(row, fmt, terminal, joined, caption, settings, error):
    text = joined(row["id"]) if row["state"] in terminal else ""
    if not text:
        raise error(409, {"code": "running", "message": "перевода ещё нет"})
    stem = caption if row["kind"] == "text" else document_stem(row["name"])
    suffix = PurePosixPath(row["name"].lower()).suffix
    try:
        name, markdown, rtl = translation_export(row, stem, fmt, suffix, settings.AUTO, settings.RTL)
    except ValueError as exc:
        status, message = exc.args
        raise error(status, {"code": "layout", "message": message}) from None
    return text, stem, suffix, name, markdown, rtl
