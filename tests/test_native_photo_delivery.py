"""Заголовки изображений, параметры запросов и завершение серий."""
from types import SimpleNamespace as Obj

import pytest

from studio_native import core


def test_decode_and_modes_before_expensive_operations(golden):
    for format_ in ("PNG", "JPEG", "GIF", None):
        for width in (20, 40, 100):
            golden(core.picture_decode, format_, width, 10, 500, True, 300, track=True)
    body = Obj(series=Obj(count=3), mask_media_id=None)
    for limit in (2, 4):
        for mask in (False, True):
            golden(core.photo_validation, body, mask, limit, track=True)
            for option in ({}, {"format": "description"}, {"format": "fast", "capabilities": []}):
                golden(core.photo_model, "srvllm", option, mask, {"fast": "upscale"}, track=True)


def test_photo_slot_order_and_transport_modes(golden):
    models = {"m1": {"release_id": "shared", "label": "M"}, "m2": {"release_id": "shared"},
              "m3": {"format": "description"}}
    golden(core.photo_release, models, track=True)
    for status in (200, 409, 401):
        golden(core.photo_released, status, "other", track=True)
    golden(core.photo_released, 409, None, track=True)
    for image, scale, mode in ((None, None, None), (b"png", None, None), (b"jpg", 2., "fast")):
        route, fields = golden(core.photo_transport, {"model": "m"}, image, scale, mode, track=True)
        if image is not None:
            assert fields["files"]["image"][1] is image
        else:
            assert route == "/images/generations" and "json" in fields
    for kind in ("description", "translation"):
        job = Obj(kind=kind, gateway_model="m", prompt="тест", image=b"\x00\x01\xff")
        golden(core.photo_text_request, job, "describe", "translate", 128, track=True)


def test_completion_clears_input_and_does_not_repeat_cancelled_jobs(golden):
    jobs = [Obj(id="old", user_id=1, state="done"), Obj(id="other", user_id=2, state="working"),
            Obj(id="target", user_id=1, state="cancelling", kind="edit")]
    assert golden(core.photo_active, jobs, 1, {"done"}, track=True) == jobs[2]
    golden(core.photo_busy, jobs[2], track=True)
    for state, resumed in (("working", False), ("queued", True), ("cancelling", False)):
        job = Obj(state=state, resumed=resumed, kind="edit", prompt="задание", mask=b"mask", image=b"png")
        golden(core.photo_begin, job, 0, 3., "resume", "work", track=True)
        golden(core.photo_stopped, job, {"translation"}, "interrupted", "restart", track=True)
        assert job.detail == ("restart" if state == "working" else "interrupted")
        golden(core.photo_settle, job, "done", "ok", 0, track=True)
        golden(core.photo_finished, job, 15., track=True)
        assert job.image is None and job.mask is None and job.prompt == "" and job.seed == 0


def test_sequence_and_gateway_failures(golden):
    golden(core.video_sequence, Obj(sequence_seconds=20, seconds=4), {"fixed_seconds": 5}, track=True)
    with pytest.raises(ValueError):
        core.video_sequence(Obj(sequence_seconds=21, seconds=1), {"fixed_seconds": 5})
    for code in (400, 409, 429, 504, 401):
        golden(core.video_refusal, code, None if code == 429 else "отказ", track=True)
