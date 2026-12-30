"""Timed voice-over of a recording in the owner's transcription queue."""

from fastapi import HTTPException

import audio
import lock_policy
import media
import operations
import protected_policy
import sections
import speeches
import translate_text
from studio_native import core, execute

MAX_CUES = 80
MAX_SECONDS = 600


def plan(uid, mode, mix, volume, *, submitting=False):
    choices = ((kind, sections.resolve(uid, kind, None, None)) for kind in ("transcribe", "translate", "speech"))
    return core.dub_request(uid, (mode, mix, volume), lock_policy.RESTRICTED.get() if submitting else None, choices,
                            (operations.check, protected_policy.api_model_trusted, speeches._read_voice), HTTPException)


def connection(job, kind):
    return core.dub_connection(job, kind, operations.check, sections.resolve, protected_policy.api_model_trusted,
                               HTTPException)


def timed_cues(segments, duration):
    return core.dubbing_cues(segments, duration, MAX_CUES, audio.AudioError)


async def _sample(src, sample, span, start):
    try:
        actual = await audio.to_wav(src, sample, max_sec=span, start=start / 1000)
        if actual >= 4.5:
            return await audio.file_io(sample.read_bytes)
    except audio.AudioError:
        pass
    finally:
        await audio.remove_temp(sample)


def audible(wav, seconds):
    return core.wave_audible(wav, seconds)


async def vot_track(source, duration, target):
    import wave
    try:
        await audio._operate("vot_voice", [source], target)
        return await audio.file_io(audible, target, duration)
    except (audio.AudioError, OSError, EOFError, wave.Error):
        return False


async def create(job, source, compressed, segments, duration, store):
    work = core.DubbingWork(job, store)
    try:
        original = timed_cues(segments, duration)
        work.stage("перевожу реплики")
        russian = await execute(core.dubbing_translate(job, original, lambda _: None))
        vot = work.temporary(".wav")
        use_vot = job.dubbing["mode"] == "vot" and await vot_track(source, duration, vot)
        if use_vot:
            sounds, times = [vot], None
        else:
            sounds, times = await execute(core.dubbing_synthesize(work, compressed, original, russian))
        work.stage("собираю видео")
        subtitles = work.temporary(".srt")
        marked, downloads = core.dub_captions(russian, original)
        await audio.file_io(subtitles.write_text, marked, "utf-8")
        output, inputs, options = work.output(source, subtitles, sounds, duration, use_vot, times)
        await audio._operate("dub", inputs, output, **options)
        job.files.append(await media.save_temporary(job.user_id, output, "video/mp4", "voiceover.mp4", 1 << 30))
        for name, data in downloads:
            job.files.append(await media.save_async(job.user_id, data, "text/plain", name))
    except (translate_text.TranslateError, OSError, ValueError, audio.AudioError) as e:
        if isinstance(e, audio.AudioError):
            raise
        raise audio.AudioError("Не удалось собрать видео с озвучкой") from None
    finally:
        await audio.remove_temp(*work.paths)
