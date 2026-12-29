"""Перевод дорожки по группам, синхронизация и политика запросов речи."""
from .reference_audio_jobs import dub_timing
from .reference_audio_pipeline import dictation_fields
from .reference_audio_transport import dub_translation, dub_parameters
from .reference_audio_wire import asr_release, speech_audio_valid
from .reference_narration import dub_batches
from .reference_speech import dub_cues
from .reference_speech_history import speech_cached_limits, speech_store_limits


class DubbingText:
    """Сначала перевод с нумерацией. При потере номеров повторить только эту группу, по одной реплике."""

    def __init__(self, cues, language):
        self.groups = dub_batches(cues)
        self.index, self.line = 0, None
        self.texts = []
        if language == "ru":
            self.texts = [text for group in self.groups for text in group]
            self.index = len(self.groups)

    def current(self):
        from .reference import numbered
        if self.index == len(self.groups):
            return None
        lines = self.groups[self.index]
        return (numbered(lines), True) if self.line is None else (lines[self.line], False)

    def append(self, text):
        from .reference import parse_numbered
        if self.index == len(self.groups):
            raise ValueError("unexpected translation")
        count = len(self.groups[self.index])
        if self.line is None:
            rows = parse_numbered(text, count)
            if not rows:
                self.line = 0
                return
            self.texts.extend(rows)
        else:
            self.texts.append(text)
            self.line += 1
            if self.line < count:
                return
        self.index += 1
        self.line = None

    def finish(self):
        if self.index != len(self.groups):
            raise ValueError("incomplete translation")
        return list(self.texts)


def dubbing_cues(segments, duration, maximum, error):
    cues = dub_cues(segments, duration, maximum)
    if not cues:
        raise error("Разделите запись на фрагменты до 80 реплик")
    return cues


def dubbing_line(text, span, limit, render, error):
    result = dub_translation(text, span, limit, render)
    if not result[0]:
        raise error("Разделите запись на фрагменты до 80 реплик")
    return result


def dubbing_add_sound(sounds, timings, path, cue, length, error):
    timing = dub_timing(*cue, length)
    if timing is None:
        raise error()
    timings.append(timing)
    sounds.append(path)


def dubbing_output(source, subtitles, sounds, duration, options, vot, timings):
    return [source, subtitles, *sounds], dub_parameters(duration, options, vot, timings)


def dictation_input(fields, languages, error):
    try:
        return dictation_fields(fields, languages)
    except ValueError as exc:
        raise error(422, {"code": "input", "message": str(exc)}) from None


def dictation_source(uid, dialog, chat, resolve, refuse):
    conn, model = resolve(uid, "dictation", None, None)
    refuse(uid, dialog, conn, chat_id=chat)
    return conn, model


def dictation_deadline(conn, model, options, now, budget):
    return now() + budget if asr_release(conn, model, options, True) else None


def speech_limit_lookup(conn, model, options, cache, timing, factory, duration):
    now, ttl = timing
    fallback = factory(duration)
    configured = options(conn, "transcribe", model).get("max_audio_seconds")
    key, cached = speech_cached_limits(conn, configured, cache, now(), ttl, factory, fallback)
    return key, cached, fallback


def speech_limit_result(cache, key, reply, decode, minimum, limits, now):
    factory, fallback = limits
    body = decode(reply) if reply.status_code == 200 else None
    return speech_store_limits(cache, key, reply.status_code, body, minimum, factory, fallback, now())


def speech_gateway_reply(reply, conn, upstream, errors):
    busy, bad, error = errors
    if reply.status_code == 503:
        raise busy(upstream.message(reply) or "карта занята")
    if reply.status_code != 200:
        raise (bad if reply.status_code == 400 else error)(upstream.gateway_error(reply, conn))
    return reply


def speech_preset_list(conn, model, options):
    return options(conn, "speech", model).get("voices", {}) if conn.kind == "openai" and not conn.s06 else {}


def speech_sound(reply, mime, error):
    if not speech_audio_valid(reply.content, reply.headers):
        raise error("служба озвучки не вернула звук")
    return reply.content, mime
