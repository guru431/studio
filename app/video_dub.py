"""Timed voice-over of a recording in the owner's transcription queue."""

from fastapi import HTTPException

import audio
import lock_policy
import operations
import protected_policy
import sections
import speeches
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
    return await execute(core.dubbing_cut_sample(src, sample, span, start))


def audible(wav, seconds):
    return core.wave_audible(wav, seconds)


async def vot_track(source, duration, target):
    return await execute(core.dubbing_voice_track(source, duration, target))


async def create(job, source, compressed, segments, duration, store):
    await execute(core.dubbing_create(job, source, compressed, segments, duration, store, lambda _: None))
