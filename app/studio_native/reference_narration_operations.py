"""Запуск очередей, голосовые образцы, чтение и выгрузка звука."""
from .reference_audio_dispatch import speech_blocked
from .reference_audio_pipeline import voice_probe
from .reference_audio_updates import speech_move_chat
from .reference_narration import speech_card, speech_ready
from .reference_speech import speech_language
from .reference_speech_records import voice_gateway
from .reference_voice_changes import voice_save_recording
from .reference_voice_editor import voice_probe_error


def media_start_runner(runners, key, runner, schedule, release):
    task = runners.get(key)
    if task is None or task.done():
        args = key if isinstance(key, tuple) else (key,)
        task = runners[key] = schedule(runner(*args))
        if release:
            task.add_done_callback(lambda t: runners.pop(key) if runners.get(key) is t else None)


def speech_public_card(row, jobs, position, queued, waiting, mark):
    out = speech_card(row, jobs.get(row["id"]), position, queued, waiting)
    if row["mcp_source"]:
        import mcp_sections
        out["mcp"] = mcp_sections.public_media_source(row["mcp_source"])
    return mark(out, "speech", row)


def speech_publish(sid, state, detail, extra, settle, epochs, notify):
    changed, dropped = settle(sid, state, detail, extra)
    epochs.pop(sid, None)
    if changed:
        notify(sid, state)
    return dropped


def speech_check_room(uid, chat, full, maximum, error):
    if full(uid, chat):
        raise error(409, {"code": "busy", "message": f"в очереди уже {maximum} озвучек — дождитесь их или отмените"})


def speech_read_language(conn, text):
    return speech_language(text) if conn.kind == "srvllm" else None


def speech_routed(uid, connection_id, get, error):
    try:
        connection = get(uid, connection_id, gate=False)
    except error:
        return False
    return connection.cleaner or connection.routed


def speech_begin_read(uid, text, restriction, services, start, error):
    default, external, voice = services
    room, enqueue = start
    conn, model = default(uid, "read_mcp", "озвучка — инструментом MCP раздела «Аудио»", restriction=restriction)
    if restriction and external(conn):
        raise error(409, restriction)
    key, name = voice(uid, conn, model)
    room(uid, None)
    return enqueue(uid, conn, model, key, name, speech_read_language(conn, text), text)


def speech_begin_saying(uid, body, saying, actions, policy, cleaner, error):
    default, unprotected, read_voice = actions
    conn, model = default(uid, "say_mcp", "для «Разговора» нужен источник озвучки через API")
    if body.chat_id is not None and not policy.api_model_trusted(conn):
        unprotected(uid, body.chat_id)
    cleaner.refuse_dialog_speech(uid, body.connection_id, conn, chat_id=body.chat_id)
    voice, _ = read_voice(uid, conn, model)
    if uid in saying:
        raise error(429, {"code": "busy", "message": "предыдущая фраза ещё озвучивается"})
    saying.add(uid)
    return conn, model, voice


def speech_allocate_part(job, mime, temp):
    part = temp(".wav" if mime == "audio/wav" else ".mp3")
    job.files.append(part)
    return part


def _check_gluing(uid, gluing, error):
    if uid in gluing:
        raise error(429, {"code": "busy", "message": "предыдущий mp3 чата ещё собирается"})


def speech_begin_join(uid, rows, gluing, error):
    ready = speech_ready(rows)
    if not ready:
        raise error(409, {"code": "not_ready", "message": "в чате ещё нет готовых озвучек"})
    _check_gluing(uid, gluing, error)
    gluing.add(uid)
    return ready


def speech_begin_export(uid, row, fmt, gluing, services, error):
    protected, path, temp = services
    mid = row["media_id"]
    if not mid or protected(uid, mid):
        raise error(409, {"code": "not_ready", "message": "выгрузка озвучки недоступна"})
    _check_gluing(uid, gluing, error)
    source, dest = path(uid, mid), temp("." + fmt)
    gluing.add(uid)
    return mid, source, dest


def speech_export_check(uid, row, mid, protected, error):
    if row["media_id"] != mid or protected(uid, mid):
        raise error(409, {"code": "changed", "message": "выгрузка озвучки недоступна"})


def speech_trash_chat(db, uid, cid, rows, terminal, actions, error):
    drop, now = actions
    if speech_blocked(rows, terminal):
        raise error(409, {"code": "running", "message": "сначала отмените идущие озвучки чата"})
    drop(uid, chat_id=cid)
    speech_move_chat(db, now(), uid, cid)


def voice_previous_sample(uid, voice_id, sample_id, lookup, maximum, bad):
    get, sample = lookup
    voice = get(uid, voice_id)
    previous = sample(uid, voice_id, sample_id) if sample_id else None
    if previous is None and voice["sample_count"] >= maximum:
        raise bad("samples", f"у голоса не больше {maximum} образцов")
    return previous


def voice_commit_sample(db, uid, voice_id, recording, previous, readers, limits, errors):
    bad, error = errors
    ident = voice_save_recording(db, uid, voice_id, recording, previous, readers, limits)
    if ident is not None:
        return ident
    if previous is not None:
        raise error(409, {"code": "changed", "message": "образец изменён — откройте голос ещё раз"})
    raise bad("samples", f"у голоса не больше {limits[0]} образцов")


def voice_probe_model(uid, body, sections, links):
    connection_id, model = body.connection_id, body.model
    if connection_id is None and not model:
        connection_id, model = voice_gateway(sections.default(uid, "speech"), links)
    return sections.resolve(uid, "speech", connection_id, model)


def voice_probe_request(uid, body, limit, select, probing, bad, error):
    text = voice_probe(body.text, limit)
    if text is None:
        raise bad("text", f"фраза пробы — от 1 до {limit} знаков")
    conn, model = select(uid, body)
    if failure := voice_probe_error(conn, probing, uid):
        raise error(409, failure)
    return conn, model, text
