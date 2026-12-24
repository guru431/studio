"""Timed voice-over of a recording in the owner's transcription queue."""
import math
import re

from fastapi import HTTPException

import audio
import clock
import document_layout
import lock_policy
import media
import operations
import protected_policy
import prompt_catalog
import sections
import speech
import speeches
import translate
import translate_text
import voices

MAX_CUES = 80
MAX_SECONDS = 600


def plan(uid, mode, mix, volume, *, submitting=False):
    if submitting and lock_policy.RESTRICTED.get().intersection({"translate", "transcribe", "speech", "media"}):
        raise HTTPException(423, {"code": "screen_locked", "message": "студия заперта"})
    if (mode not in ("timed", "samples", "vot") or mix not in ("mix", "replace", "add") or not 0 <= volume <= 1):
        raise HTTPException(422, {"code": "dub", "message": "Проверьте параметры озвучки видео"})
    operations.check(uid)
    sources = {}
    for kind in ("transcribe", "translate", "speech"):
        conn, model = sections.resolve(uid, kind, None, None)
        if not protected_policy.api_model_trusted(conn) or not conn.proxied:
            raise HTTPException(409, {"code": "dub", "message": "Для озвучки по репликам нужны внутренние подключения"})
        sources[kind] = (conn.id, model, conn.base_url)
    if mode == "samples" and conn.kind != "srvllm":
        raise HTTPException(409, {"code": "dub", "message": "Для временных образцов нужен голосовой шлюз"})
    voice, _ = speeches._read_voice(uid, conn, model)
    return dict(sources=sources, mode=mode, mix=mix, volume=volume, voice=voice)


def connection(job, kind):
    operations.check(job.user_id)
    cid, name, url = job.dubbing["sources"][kind]
    conn, model = sections.resolve(job.user_id, kind, cid, name)
    if not protected_policy.api_model_trusted(conn) or not conn.proxied or (conn.id, model, conn.base_url) != (cid, name, url):
        raise HTTPException(409, {"code": "dub", "message": "Проверьте параметры озвучки видео"})
    return conn, model


def timed_cues(segments, duration):
    cues = []
    for row in segments:
        start, end = max(0, round(row["start"]*1000)), min(round(duration*1000), round(row["end"]*1000))
        text = " ".join(row["text"].split()).replace("-->", "→")
        if end > start and text:
            cues.append((start, end, text))
    if not cues or len(cues) > MAX_CUES or any(len(text) > 1000 for _, _, text in cues):
        raise audio.AudioError("Разделите запись на фрагменты до 80 реплик")
    return sorted(cues)


async def _when_available(job, section, run):
    started = clock.NOW()
    while True:
        conn, model = connection(job, section)
        try:
            return await run(conn, model)
        except (speech.Busy, translate_text.Busy):
            if clock.NOW()-started > 1800:
                raise audio.AudioError("Не удалось собрать видео с озвучкой") from None
            await clock.SLEEP(5)


async def translated(job, cues):
    glossary, tone = translate.preferences(job.user_id)
    texts = []
    for start in range(0, len(cues), 6):
        lines = [text for _, _, text in cues[start:start+6]]
        if job.language == "ru":
            texts.extend(lines)
            continue
        async def convert(text, blocks):
            return await _when_available(job, "translate", lambda conn, model: translate_text.chunk(
                conn, model, text, job.language or translate_text.AUTO, "ru", lambda _: None,
                blocks=blocks, subtitle=True, glossary=glossary, tone=tone))
        answer = await convert(translate_text.numbered(lines), True)
        group = translate_text.parse_numbered(answer, len(lines))
        if not group:
            group = []
            for line in lines:
                group.append(await convert(line, False))
        texts.extend(group)
    result = []
    for (a, b, _), text in zip(cues, texts, strict=True):
        text = " ".join(text.split()).replace("-->", "→")
        if not text or len(text) > speeches.SAY_MAX:
            raise audio.AudioError("Разделите запись на фрагменты до 80 реплик")
        if len(text) > 17 * (b-a)/1000:
            text = re.sub(r"(?i)\bв настоящее время\b", "сейчас", text)
            text = re.sub(r"(?i)\bдля того чтобы\b", "чтобы", text)
            maximum = max(1, round(17*(b-a)/1000))
            shortening = prompt_catalog.render("dub_shorten_system")
            task = prompt_catalog.render("dub_shorten_task", length=len(text), max_chars=maximum, text=text)
            if len(text) > maximum and (shortening or task):
                compact = await _when_available(job, "translate", lambda conn, model: translate_text.chunk(
                    conn, model, task or f"Сократи до {maximum} знаков без потери смысла.\n{text}",
                    "ru", "ru", lambda _: None, system_override=shortening or "Верни только сокращённую реплику."))
                if 0 < len(compact.strip()) < len(text):
                    text = " ".join(compact.split()).replace("-->", "→")
        result.append((a, b, text))
    return result


async def synthesis(job, src, original, translated_cues, temporary, stage):
    conn, model = connection(job, "speech")
    if conn.kind == "srvllm":
        fallback = await voices.reference(job.user_id, job.dubbing["voice"])
        await speech.free_card(conn)
    else:
        fallback = job.dubbing["voice"]
    sounds, timings = [], []
    for i, (start, end, text) in enumerate(translated_cues):
        stage("озвучиваю реплики")
        reference = fallback
        span = (end-start)/1000
        if job.dubbing["mode"] == "samples" and 4.5 <= span <= 15:
            sample = temporary(".wav")
            try:
                actual = await audio.to_wav(src, sample, max_sec=span, start=start/1000)
                if actual >= 4.5:
                    reference = (await audio.file_io(sample.read_bytes), original[i][2])
            except audio.AudioError:
                pass
            finally:
                await audio.remove_temp(sample)
        async def say(ref):
            return await _when_available(job, "speech", lambda conn, model: speech.say(conn, model, text, ref, "ru"))
        try:
            raw, mime = await say(reference)
        except speech.BadRequest:
            if reference is fallback:
                raise
            raw, mime = await say(fallback)
        path = temporary(".wav" if mime == "audio/wav" else ".mp3")
        await audio.file_io(path.write_bytes, raw)
        length = await audio.probe(path)
        if not math.isfinite(length) or length > 120:
            raise audio.AudioError()
        if i+1 < len(original):
            end = min(end, max(start+100, original[i+1][0]))
        else:
            end = max(end, start + math.ceil(length*500))
        speed = min(8.0, max(1.0, length*1000 / (end-start)))
        timings.append([start, end, round(speed, 4)])
        sounds.append(path)
    return sounds, timings


async def chunks(path):
    from async_file import reading
    async with reading(path) as stream:
        while block := await audio.file_io(stream.read, 1 << 20):
            yield block


def audible(wav, seconds):
    from array import array
    import wave

    with wave.open(str(wav), "rb") as stream:
        if stream.getsampwidth() != 2 or stream.getnchannels() != 1:
            return False
        rate = stream.getframerate()
        if not 0.75 * seconds <= stream.getnframes()/rate <= seconds*1.15:
            return False
        blocks = voiced = 0
        while raw := stream.readframes(rate//4):
            samples = array("h", raw)
            blocks += 1
            if max(map(abs, samples[::16]), default=0) > 450:
                voiced += 1
        return blocks > 0 and voiced >= blocks*0.1


async def vot_track(source, duration, target):
    import wave
    try:
        await audio._operate("vot_voice", [source], target)
        return await audio.file_io(audible, target, duration)
    except (audio.AudioError, OSError, EOFError, wave.Error):
        return False


async def create(job, source, compressed, segments, duration, store):
    paths = []

    def temporary(suffix):
        path = audio.temp(suffix)
        paths.append(path)
        return path

    def stage(text):
        job.stage, job.stage_at = text, clock.NOW()
        store(job)

    try:
        original = timed_cues(segments, duration)
        stage("перевожу реплики")
        russian = await translated(job, original)
        vot = temporary(".wav")
        if job.dubbing["mode"] == "vot" and await vot_track(source, duration, vot):
            sounds, times = [vot], [[0, round(duration*1000), 1]]
        else:
            sounds, times = await synthesis(job, compressed, original, russian, temporary, stage)
        stage("собираю видео")
        subtitles = temporary(".srt")
        marked = list(russian)
        start, end, text = marked[0]
        marked[0] = start, end, "Синтез речи\n" + text
        await audio.file_io(subtitles.write_text, document_layout.srt(marked), "utf-8")
        output = temporary(".mp4")
        await audio._operate("dub", [source, subtitles, *sounds], output, cues=times,
                             duration=round(duration*1000), mix=job.dubbing["mix"], volume=job.dubbing["volume"])
        job.files.append(await media.save_stream(job.user_id, chunks(output), "video/mp4", "voiceover.mp4", 1 << 30))
        for name, items in (("ru.srt", russian), ("original.srt", original)):
            job.files.append(await media.save_async(job.user_id, document_layout.srt(items).encode(), "text/plain", name))
    except (translate_text.TranslateError, OSError, ValueError, audio.AudioError) as e:
        if isinstance(e, audio.AudioError):
            raise
        raise audio.AudioError("Не удалось собрать видео с озвучкой") from None
    finally:
        await audio.remove_temp(*paths)
