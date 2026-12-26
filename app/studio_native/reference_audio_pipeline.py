"""План запуска FFmpeg, лимиты звука и подготовка полей ввода."""
import unicodedata

from .reference_audio_jobs import check_audio_job
from .reference_media import audio_plan, voiceover
from .reference_narration import asr_language
from .reference_speech import render_srt


def dictation_fields(fields, languages):
    try:
        language = asr_language(fields.get("language"), languages)
    except ValueError:
        raise ValueError("язык ввода — Авто, русский или английский") from None
    dialog = fields.get("connection_id") or ""
    if dialog and not (dialog.isascii() and dialog.isdigit() and len(dialog) <= 18):
        raise ValueError("подключение диалога — число")
    return language, int(dialog) if dialog else None, fields.get("chat_id") or None


def audio_command(binary, operation, sources, destination, timing, speed, options, exports):
    paths = [str(path) for path in sources]
    if operation == "dub":
        if len(paths) > 1:
            paths[1] = sources[1].as_posix()
        return voiceover(binary, paths, str(destination), options), None, None
    listing = destination.with_suffix(".txt") if operation in ("concat", "concat_video") else None
    codec = exports[operation.removeprefix("speech-")][0] if operation.startswith("speech-") else ""
    argv, text = audio_plan(binary, operation, paths, str(destination), timing, (str(speed), codec),
                            str(listing) if listing else None)
    return argv, text, listing


def audio_job_files(name, operation, count, options, types, maximum):
    check_audio_job(name, operation, count, options, types, maximum)
    ext = types[operation]
    return [str(i) for i in range(count)], "result." + ext if ext else None


def audio_copy(read, write, remaining):
    while chunk := read(min(1 << 20, remaining + 1)):
        if len(chunk) > remaining:
            return None
        write(chunk)
        remaining -= len(chunk)
    return remaining


def voice_probe(text, limit):
    text = " ".join(unicodedata.normalize("NFC", text).split())
    return text if 1 <= len(text) <= limit else None


def speech_sample_fields(text, opts, languages):
    language = opts.get("voice_language", "auto")
    if language not in languages or not 1 <= len(text) <= 500:
        raise ValueError("Выберите язык и введите до 500 знаков")
    return {"text": text, "language": language}


def dub_settings(mode, mix, volume):
    return mode in ("timed", "samples", "vot") and mix in ("mix", "replace", "add") and 0 <= volume <= 1


def dub_captions(russian, original):
    marked = list(russian)
    start, end, text = marked[0]
    marked[0] = start, end, "Синтез речи\n" + text
    return render_srt(marked), [("ru.srt", render_srt(russian).encode()),
                                ("original.srt", render_srt(original).encode())]


def dub_plan(cues, original, mode):
    plan = []
    for i, (start, end, text) in enumerate(cues):
        span = (end - start) / 1000
        sample = span if mode == "samples" and 4.5 <= span <= 15 else None
        next_start = original[i+1][0] if i+1 < len(original) else None
        plan.append((start, end, text, sample, next_start))
    return plan
