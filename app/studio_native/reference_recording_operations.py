"""Временные файлы звука, загрузка, правки и выдача расшифровок."""
from io import BytesIO

from .reference_audio_history import transcript_detach
from .reference_audio_transport import dub_upload
from .reference_audio_updates import transcript_apply_edits
from .reference_audio_wire import dub_locked
from .reference_media import probe_seconds
from .reference_recording_report import minutes_document
from .reference_speech_history import transcript_file_info, transcript_patch
from .reference_speech_records import transcript_attachment, transcript_ready


def recording_probe(data, error):
    seconds = probe_seconds(data)
    if seconds is None:
        raise error()
    if seconds <= 0:
        raise error("в записи нет звука")
    return seconds


def recording_clean_temp(folder):
    folder.mkdir(parents=True, exist_ok=True)
    for path in folder.iterdir():
        path.unlink(missing_ok=True)


def recording_clear_worker(directory, remove):
    if directory.exists():
        remove(directory)
    directory.mkdir(mode=0o700, parents=True)


def recording_remove_temp(paths, log):
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("звук: временный файл не удалён (%s)", type(exc).__name__)


def recording_worker_reply(work, disconnected, maximum, error):
    if disconnected.done():
        return None
    data = work.result()
    if len(data) > maximum:
        raise error()
    return data


def recording_playback_block(path, offset):
    with path.open("rb") as source:
        source.seek(offset)
        return source.read(1 << 20)


def recording_minutes(text, kind, mark, forms, marks, error):
    from docx import Document
    from docx.oxml import parse_xml

    report = minutes_document(text, kind, mark, forms, marks, Document, parse_xml)
    if report is None:
        raise error("Проверьте текст и форму протокола")
    doc, md = report
    output = BytesIO()
    doc.save(output)
    return [("minutes.md", md), ("minutes.docx", output.getvalue())]


def recording_source(job, path, http, error):
    try:
        return path(job.user_id, job.listen_media_id or job.source_media_id)
    except http:
        raise error("запись удалена") from None


def recording_discard(done, copy, files):
    if done:
        return []
    return [copy, *files] if copy is not None else list(files)


def recording_mcp_language(value, bad):
    if len(value or "") > 200:
        raise bad("слишком длинный код языка распознавания")
    return value or None


def recording_upload_fields(headers, maximum, forms, kinds, selection, error):
    name, mime, length, kind = transcript_file_info(headers, maximum, forms.AUDIO_EXT)
    if mime is None:
        raise error(415, {"code": "format", "message": forms.NOT_AUDIO})
    if kind and (kind not in kinds or selection):
        raise error(422, {"code": "minutes", "message": "Проверьте текст и форму протокола"})
    return name, mime, length, kind


def recording_upload_plan(uid, restricted, headers, engine, queue, bad, error):
    conn, model, mcp = engine
    full, busy = queue
    if dub_locked(restricted, False):
        raise error(423, {"code": "screen_locked", "message": "студия заперта"})
    if full(uid):
        raise busy()
    try:
        selected = dub_upload(headers, bool(mcp))
    except ValueError:
        raise bad("Проверьте параметры озвучки видео") from None
    if selected:
        import video_dub
        dub = video_dub.plan(uid, *selected, submitting=True)
        if (conn.id, model, conn.base_url) != dub["sources"]["transcribe"]:
            raise bad("Проверьте параметры озвучки видео")
        return dub


def recording_done(row, error):
    if not transcript_ready(row):
        raise error(409, {"code": "running", "message": "расшифровка ещё не готова"})
    return row


def recording_edit(db, uid, tid, body, segments, actions, marker):
    check, done, rename = actions
    checked = check(body, segments)
    row = done(uid, tid)
    if body.name is not None:
        rename(uid, tid, body.name)
    shown, stored, text = transcript_patch(row, segments, checked, *marker)
    transcript_apply_edits(db, stored, text, tid)
    return shown


def recording_remove_source(db, uid, tid, playback, info, actions, error):
    listen, size = playback
    check, done, media = actions
    if info.st_size <= 0 or info.st_size != size:
        raise error(404, media.GONE)
    check(uid)
    source = done(uid, tid)["source_media_id"]
    if transcript_detach(db, uid, tid, source, listen, media.referenced):
        return source


def recording_to_chat(row, text, maximum, error):
    attachment = transcript_attachment(row, text, maximum)
    if attachment is None:
        limit = f"{maximum:,}".replace(",", " ")
        raise error(413, {"code": "too_big", "message": f"расшифровка длиннее {limit} знаков — в чат её не передать"})
    return attachment
