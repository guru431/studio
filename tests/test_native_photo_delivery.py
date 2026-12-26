"""Заголовки изображений, параметры запросов и завершение серий."""
from copy import deepcopy
from types import SimpleNamespace as Obj

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    original = deepcopy(args)
    expected = getattr(reference, name)(*original)
    result = getattr(core, name)(*args)
    assert result == expected and original == args
    return result


def test_decode_and_modes_before_expensive_operations():
    for format_ in ("PNG", "JPEG", "GIF", None):
        for width in (20, 40, 100):
            same("picture_decode", format_, width, 10, 500, True, 300)
    body = Obj(series=Obj(count=3), mask_media_id=None)
    for limit in (2, 4):
        for mask in (False, True):
            same("photo_validation", body, mask, limit)
            for option in ({}, {"format": "description"}, {"format": "fast", "capabilities": []}):
                same("photo_model", "srvllm", option, mask, {"fast": "upscale"})


def test_photo_slot_order_and_transport_modes():
    models = {"m1": {"release_id": "shared", "label": "M"}, "m2": {"release_id": "shared"},
              "m3": {"format": "description"}}
    same("photo_release", models)
    for status in (200, 409, 401):
        same("photo_released", status, "other")
    same("photo_released", 409, None)
    for image, scale, mode in ((None, None, None), (b"png", None, None), (b"jpg", 2., "fast")):
        route, fields = same("photo_transport", {"model": "m"}, image, scale, mode)
        if image is not None:
            assert fields["files"]["image"][1] is image
        else:
            assert route == "/images/generations" and "json" in fields
    for kind in ("description", "translation"):
        job = Obj(kind=kind, gateway_model="m", prompt="тест", image=b"\x00\x01\xff")
        same("photo_text_request", job, "describe", "translate", 128)


def test_completion_clears_input_and_does_not_repeat_cancelled_jobs():
    jobs = [Obj(id="old", user_id=1, state="done"), Obj(id="other", user_id=2, state="working"),
            Obj(id="target", user_id=1, state="cancelling", kind="edit")]
    assert same("photo_active", jobs, 1, {"done"}) == jobs[2]
    same("photo_busy", jobs[2])
    for state, resumed in (("working", False), ("queued", True), ("cancelling", False)):
        job = Obj(state=state, resumed=resumed, kind="edit", prompt="задание", mask=b"mask", image=b"png")
        same("photo_begin", job, 0, 3., "resume", "work")
        same("photo_stopped", job, {"translation"}, "interrupted", "restart")
        assert job.detail == ("restart" if state == "working" else "interrupted")
        same("photo_settle", job, "done", "ok", 0)
        same("photo_finished", job, 15.)
        assert job.image is None and job.mask is None and job.prompt == "" and job.seed == 0


def test_sequence_and_gateway_failures():
    same("video_sequence", Obj(sequence_seconds=20, seconds=4), {"fixed_seconds": 5})
    for module in (reference, core):
        with pytest.raises(ValueError):
            module.video_sequence(Obj(sequence_seconds=21, seconds=1), {"fixed_seconds": 5})
    for code in (400, 409, 429, 504, 401):
        same("video_refusal", code, None if code == 429 else "отказ")
