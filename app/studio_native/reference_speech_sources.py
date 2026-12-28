"""Проверка источников озвучки и выдача записей звука."""
from .reference_activity import transcript_view
from .reference_agent_json import json_decode
from .reference_audio_dispatch import transcript_display, transcript_file_query
from .reference_audio_history import audio_settle
from .reference_audio_pipeline import dub_settings
from .reference_audio_queue import speech_insert
from .reference_audio_wire import dub_locked, dub_target_matches
from .reference_content_delivery import reading_origin, reading_voice
from .reference_document_flows import document_mcp_model
from .reference_narration import speech_input, speech_service_voice, speech_queue
from .reference_section_tools import dub_sources
from .reference_speech_history import speech_source_refusal, transcript_response
from .reference_voice_editor import voice_live_draft
from .reference_voice_samples import voice_draft_info


def audio_owned(db, query, message, error):
    row = db.execute(*query).fetchone()
    if row is None:
        raise error(404, {"code": "gone", "message": message})
    return row


def speech_text_input(raw, limit, error):
    text = speech_input(raw, limit)
    if text is None:
        raise error(422, {"code": "text", "message": f"текст — от 1 до {limit} знаков"})
    return text


def speech_voice_name(uid, conn, model, voice, lookup, presets, error):
    if conn.kind == "srvllm":
        return lookup(uid, voice)["name"]
    try:
        return speech_service_voice(presets(conn, model), voice)
    except ValueError as exc:
        raise error(422, {"code": "voice", "message": str(exc)}) from None


def speech_from_mcp(uid, body, chat, text, choice, check, validate):
    selection, source, limit = choice
    lookup, active, room = check
    voice = selection.voice_id or body.voice.strip()
    name = lookup(uid, voice)["name"] if selection.voice_id else voice
    model = document_mcp_model(source)
    active(uid)
    room(uid, chat)
    return text or validate(body.text, limit), None, model, voice, name, body.language, source, limit


def speech_from_model(uid, body, chat, text, resolve, check, limit):
    validate, voice_name, room = check
    conn, model = resolve(uid, "speech", body.connection_id, body.model)
    text = text or validate(body.text, limit(conn))
    voice = body.voice.strip()
    name = voice_name(uid, conn, model, voice)
    room(uid, chat)
    return text, conn, model, voice, name, body.language if conn.kind == "srvllm" else None, None, limit(conn)


def speech_enqueue(db, uid, engine, sample, text, limit, chat, queue, adapters, error):
    conn, model, source = engine
    voice, name, language = sample
    queued, now, step = queue
    new_id, epochs, capture = adapters
    plan = speech_queue(text, limit, bool(source), chat, now, step, new_id)
    if plan is None:
        raise error(413, {"code": "too_big", "message": "Слишком много частей озвучки для выбранного инструмента"})
    statement, rows = speech_insert(plan, uid, conn, model, voice, name, language, queued, source)
    first = rows[0][0]
    for fields in rows:
        db.execute(statement, fields)
        epochs[fields[0]] = capture(uid)
    return first, len(plan)


def speech_chat_rows(db, uid, chat, error):
    rows = db.execute("SELECT * FROM speeches WHERE user_id = ? AND chat_id = ? AND deleted IS NULL"
                      " ORDER BY created, rowid", (uid, chat)).fetchall()
    if not rows:
        raise error(404, {"code": "gone", "message": "такого чата озвучки нет"})
    return rows


def speech_read_voice(db, uid, conn, model, order, voices, error):
    choice = reading_voice(db, uid, conn, model, order, *voices)
    if choice is None:
        words = ("голосов пока нет — добавьте голос в настройках раздела «Аудио»" if conn.kind == "srvllm"
                 else "сначала озвучьте текст голосом этого сервиса")
        raise error(409, {"code": "voice", "message": words})
    return choice


def speech_default(uid, code, message, restriction, services, error):
    resolve, servers, external = services
    try:
        return resolve(uid, "speech", None, None)
    except error as e:
        if e.detail.get("code") != "no_model":
            raise
        refusal = speech_source_refusal(servers(uid, enabled_only=True), restriction, code, message, external)
        if refusal is None:
            raise
        raise error(409, refusal) from None


def speech_restriction(db, uid, origin, protect, cleaner, lookup, error):
    if origin.kind == "chat":
        protect(uid, origin.id)
    issue = reading_origin(db, uid, origin, cleaner.dialog_routed, *lookup)
    if issue == "protected":
        raise error(409, {"code": "protected", "message": "Защищённый источник MCP"})
    if issue is None:
        return None
    messages = {"cleaner_dialog": cleaner.DIALOG_SPEECH, "cleaner_ocr": cleaner.OCR_PRIVATE,
                "cleaner_translate": "перевод сделан через Cleaner, а модель речи внешняя — выберите внутреннюю модель речи"}
    return {"code": issue, "message": messages[issue]}


def transcript_card(db, row, segments, jobs, label, view, public):
    edits, detail, waiting = view
    edits = edits(row)
    stage = transcript_display(row, jobs, detail, waiting)
    out = transcript_view(row, stage, edits, label)
    if row["mcp_source"]:
        out["mcp"] = public(row["mcp_source"])
    if segments is not None:
        files = db.execute(*transcript_file_query(row, False)).fetchall()
        transcript_response(out, segments, files)
    return out


def transcript_finish(db, ident, status, detail, now, extra, caches, notify):
    changed, _ = audio_settle(db, ident, status, detail, now, extra, None)
    for cache in caches:
        cache.pop(ident, None)
    if changed:
        notify("transcripts", ident)


def voice_saved_draft(uid, token, decrypt, invalid, now, alive, referenced):
    if len(token) > 512:
        return None
    try:
        record = json_decode(decrypt(token.encode("ascii")))
        draft = voice_draft_info(record, uid, now())
    except (invalid, TypeError, ValueError):
        return None
    return voice_live_draft(draft, uid, alive, referenced)


def dub_request(uid, options, restricted, choices, adapters, error):
    mode, mix, volume = options
    active, trusted, read_voice = adapters
    if restricted is not None and dub_locked(restricted, True):
        raise error(423, {"code": "screen_locked", "message": "студия заперта"})
    if not dub_settings(mode, mix, volume):
        raise error(422, {"code": "dub", "message": "Проверьте параметры озвучки видео"})
    active(uid)
    try:
        sources, conn, model = dub_sources(mode, choices, trusted)
    except ValueError as exc:
        raise error(409, {"code": "dub", "message": str(exc)}) from None
    voice, _ = read_voice(uid, conn, model)
    return dict(sources=sources, mode=mode, mix=mix, volume=volume, voice=voice)


def dub_connection(job, kind, active, resolve, trusted, error):
    active(job.user_id)
    cid, name, url = job.dubbing["sources"][kind]
    conn, model = resolve(job.user_id, kind, cid, name)
    if not trusted(conn) or not dub_target_matches(conn, model, (cid, name, url)):
        raise error(409, {"code": "dub", "message": "Проверьте параметры озвучки видео"})
    return conn, model
