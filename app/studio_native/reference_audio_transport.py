"""Пакеты распознавания и синтеза, вход аудиообработчика и подгонка реплик."""
from urllib.parse import urlencode

from .reference_audio_jobs import dub_line
from .reference_media_gateway import asr_plan, tts_plan
from .reference_speech import speech_segments, labeled_segments, srt_segments


def asr_request(conn, model, option, language, dictation, query, audio, timeouts):
    path, fields, retry = asr_plan(conn.kind, conn.s06, model, option, language, dictation, query)
    normal, lite, external = timeouts
    url = f"{conn.base_url}{path}"
    if path == "/speech/asr":
        return path, f"{url}?{urlencode(fields)}", normal, {"files": {"audio_file": audio}}, None
    timeout = {"/speech/lite/transcriptions": lite, "/audio/transcriptions": external}.get(path, normal)
    files = {"file": audio}
    return path, url, timeout, {"data": fields, "files": files}, {"data": retry, "files": files} if retry is not None else None


def asr_result(body, path, dictation, segment):
    if dictation or path == "/speech/lite/transcriptions":
        text = body.get("text")
        text = text.strip() if isinstance(text, str) else ""
        if dictation:
            return text
        body = {"text": text}
    return [segment(*s) for s in speech_segments(body)]


def asr_text_segments(text, srt, segment):
    rows = srt_segments(text) if srt else labeled_segments(text)
    return [segment(*row) for row in rows]


def tts_request(conn, model, option, text, voice, language, timeouts):
    sample = conn.kind == "srvllm"
    route, fields, mime = tts_plan(sample, model, option, text, voice, language)
    url = f"{conn.base_url}{route}"
    if sample:
        return url, timeouts[0], {"data": fields, "files": {"ref_audio": ("voice.wav", voice[0], "audio/wav")}}, mime
    return url, timeouts[1], {"json": fields}, mime


def audio_environment(environ, windows):
    env = {"PATH": environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "LANG": "C.UTF-8", "HOME": "/nonexistent"}
    if windows:
        env["SYSTEMROOT"] = environ.get("SYSTEMROOT", r"C:\Windows")
    return env


def audio_sources(count, sizes, parts_max, size_max):
    return 0 < count <= parts_max and sum(sizes) <= size_max


def audio_compatible(formats):
    unique = set(formats)
    return len(unique) == 1 and None not in unique


def dub_translation(text, duration, limit, render):
    text, maximum = dub_line(text, duration, limit)
    if maximum is not None:
        shortening = render("dub_shorten_system")
        task = render("dub_shorten_task", length=len(text), max_chars=maximum, text=text)
        if len(text) > maximum and (shortening or task):
            return (text, task or f"Сократи до {maximum} знаков без потери смысла.\n{text}",
                    shortening or "Верни только сокращённую реплику.")
    return text, None, None


def dub_upload(headers, mcp):
    mode = headers.get("x-studio-dub")
    if mode:
        if mcp or headers.get("x-studio-confirmed") != "1":
            raise ValueError()
        try:
            volume = float(headers.get("x-studio-volume", "0.3"))
        except ValueError:
            raise ValueError() from None
        return mode, headers.get("x-studio-mix", "mix"), volume


def dub_parameters(duration, options, vot, timings):
    millis = round(duration * 1000)
    return {"cues": [[0, millis, 1]] if vot else timings, "duration": millis,
            "mix": options["mix"], "volume": options["volume"]}
