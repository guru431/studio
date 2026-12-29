"""Вызовы шлюза галереи, повторная проверка доступа и обмен с записью."""
from .reference_audio_pipeline import speech_sample_fields
from .reference_file_api import face_output
from .reference_gallery_state import photo_accept_text
from .reference_gallery_updates import photo_move_to_trash
from .reference_photo_delivery import photo_text_request, photo_transport
from .reference_speech_records import transcript_stem


def photo_cancel_series(uid, ident, jobs, prune, row, cancel):
    prune()
    job = jobs.get(ident)
    if job is None or job.user_id != uid:
        return {"state": row(uid, ident)["state"]}
    for item in job.series or [job]:
        cancel(item)
    return {"state": job.state}


def photo_delete_record(db, uid, ident, jobs, terminal, actions, error):
    remote, output, get, now = actions
    item = remote(uid, ident)
    if item is not None:
        from mcp_sections import trash_gallery
        trash_gallery(item, "photo", source_id=output(item)["source_media_id"])
        return False
    if get(uid, ident)["state"] not in terminal:
        raise error(409, {"code": "running", "message": "сначала отмените"})
    photo_move_to_trash(db, now(), ident)
    jobs.pop(ident, None)
    return True


def photo_slot_plan(job, payload, default, upscale, error):
    if job.state == "cancelling":
        raise error("cancelled", "отменено")
    timeout = job.options.get("timeout") or default
    mode = upscale(job.conn, job.model) if job.upscale_scale is not None else None
    try:
        route, fields = photo_transport(payload, job.image, job.upscale_scale, mode)
    except ValueError as exc:
        raise error("model", str(exc)) from None
    return timeout, route, fields


def _answer(reply, conn, upstream, error):
    if reply.status_code != 200:
        raise error(f"http_{reply.status_code}", upstream.gateway_error(reply, conn))
    return upstream.json_body(reply)


def photo_read_result(reply, conn, upstream, png, external, error):
    body = _answer(reply, conn, upstream, error)
    return png(body, external=True) if external else png(body)


def photo_begin_text(job, description, translation, tokens, error):
    if job.state == "cancelling":
        raise error("cancelled", "отменено")
    payload = photo_text_request(job, description, translation, tokens)
    job.description_started = True
    return payload


def photo_finish_text(job, reply, upstream, words, error):
    body = _answer(reply, job.conn, upstream, error)
    if failure := photo_accept_text(job, body, words):
        raise error(*failure)


def sample_voice_fields(files, options, languages, documents):
    (_, sample), (_, raw) = files
    text = documents._plain(raw).strip()
    try:
        return sample, speech_sample_fields(text, options, languages)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None


def sample_face_plan(new_id, options, graph):
    ident = "studio-" + new_id().hex
    source, target = ident + "-source.png", ident + "-target.png"
    return ident, source, target, graph(source, target, options, ident)


def sample_face_download(response, key, ident):
    info = response.get(key)
    if info:
        return {"filename": face_output(info, ident), "type": "output"}


def workbench_recording(request, target, filename, services, fail, not_audio):
    transcribe, quote, transcripts = services
    mime = transcribe(filename)
    if mime is None:
        fail(415, "format", not_audio)
    try:
        length = target.stat().st_size
    except FileNotFoundError:
        fail(404, "not_found", "Файл не найден")
        raise
    name = transcripts._name(quote(filename))
    conn, model, _ = transcripts._source(request.state.user.id, None)
    language = transcripts._language(request.headers.get("x-studio-language")) if request.headers.get("x-studio-dub") else None
    return name, mime, conn, model, language, length


def recording_export(row, result, segments, fmt, lang, exports, disposition):
    stem = transcript_stem(row["name"])
    if fmt == "docx":
        body = exports.docx(segments, stem, lang)
    else:
        body = (exports.txt(segments, lang) if fmt == "txt"
                else exports.srt(segments, result.get("raw"), lang)).encode("utf-8")
    headers = {"Content-Disposition": disposition(f"{stem}.{fmt}"), "Cache-Control": "no-store"}
    return body, exports.TYPES[fmt], headers
