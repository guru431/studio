"""Равенство запросов галереи, сроков хранения и состояний заданий."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference


def test_recovery_and_ancestors():
    for sources in ([], ["a"], ["a", "b", "символ ?"]):
        assert core.gallery_ancestors(7, sources, 50) == reference.gallery_ancestors(7, sources, 50)
    args = (1000.1, 120, "стоп", "рестарт", "повтор")
    assert core.photo_recovery(*args) == reference.photo_recovery(*args)


def test_photo_record_snapshot_keeps_original_chain():
    previous = [{"kind": "upload", "media_id": "m"}]
    job = SimpleNamespace(id="key", user_id=1, kind="edit", model="pic", prompt="снег", size="32x64", seed=1,
                          started=99.5, state="queued", detail="", mask_media_id="mask", source_media_id="m",
                          upscale_scale=None)
    args = job, previous, 0.0, "фото", True, "route"
    assert core.photo_record(*args) == reference.photo_record(*args)
    assert previous == [{"kind": "upload", "media_id": "m"}]


@pytest.mark.parametrize("sequence", [None, 48])
def test_video_record_and_partial(sequence):
    body = SimpleNamespace(sequence_seconds=sequence, seconds=12, quality="hd", smooth=True, model="m")
    for result in ({}, {"status": "in_progress", "seed": 3, "progress": 70, "prompt_source": "given"}):
        args = result, ("queued", "in_progress"), 5, [], "key", 2, 4, None, "pic", "лиса", body, 10.01
        assert core.video_record(*args) == reference.video_record(*args)
    for partial in (None, ("первый",)):
        args = "key", "failed", "ошибка", None, partial, 101, "state IN ('queued', 'in_progress')"
        assert core.video_completion(*args) == reference.video_completion(*args)


def test_delivery_lifetime_and_owner():
    def simulate(module):
        jobs = {k: SimpleNamespace(id=k, user_id=uid, kind="translation", state="done", description=k,
                                  delivered_at=t, finished_at=t) for k, uid, t in [
            ("old", 2, 10), ("sent", 2, 89), ("edge", 3, 90), ("own", 2, 95)]}
        module.photo_prune(jobs, 100, 50, 10)
        module.photo_acknowledge(jobs["edge"], 2, "translation")
        module.photo_acknowledge(jobs["own"], 2, "description")
        left = [j.description for j in jobs.values()]
        cancelled = []
        module.photo_forget(jobs.values(), 2, lambda job: cancelled.append((job.id, job.description)))
        return left, cancelled

    assert simulate(core) == simulate(reference) == ([None, "edge", "own"], [("sent", None), ("own", None)])
