"""Запуск серий, повтор по снимку и опрос подключений."""
from copy import deepcopy
from itertools import count
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    original = deepcopy(args)
    expected = getattr(reference, name)(*original)
    result = getattr(core, name)(*args)
    assert result == expected and original == args
    return result


def test_photo_series_fields_and_snapshots():
    for value in ("0", "16", "01", "001", "17", "١"):
        same("photo_limit", value, 4)
    option = dict(format="upscale", capabilities=["mask", "custom"])
    assert same("photo_choice", [(1, {}), (2, {"m": option})], "upscale", "custom") == (2, "m")
    for kind in ("srvllm", "api"):
        for features in (option, {}, {"capabilities": None}):
            same("photo_support", kind, features, "seed")
    same("photo_request", {"seed": "", "series": '{"count":2}'})
    rows = same("photo_variations", ["a", "b"], [0, 1], [None, .8], 123.0, .6, True)
    assert rows[0]["started"] > rows[1]["started"] and rows[1]["state"] == "queued"
    row = dict(id="a", user_id=1, prompt="тест", size="1x1", seed=4, created=2., kind="edit", strength=None,
               source_media_id="src", mask_media_id="mask")
    for scale, kind in ((None, "brush"), (2, "upscale")):
        values = same("photo_recovered", row, 12, "model", "resume", scale)
        job = SimpleNamespace(**values, finished_at=None)
        assert same("photo_status", job, 3.9)["elapsed"] == 1
        assert same("photo_step", job, .5, None, False)["kind"] == kind
    assert same("fit_brush", "PNG", 100, 100, (50, 50), 10000)
    assert not same("fit_brush", "PNG", 100, 120, (50, 50), 12000)


def test_photo_contents_and_current_job():
    for row in (None, {}, {"seed": False}, {"url": "https://example.org"},
                {"b64_json": "YQ==", "seed": 0}, {"b64_json": None, "url": "relative"}):
        same("photo_result", {"data": [row]})
    jobs = [SimpleNamespace(user_id=uid, kind="description", state=state, description=description, started=i)
            for i, (uid, state, description) in enumerate(((1, "working", None), (1, "done", "ok"), (1, "done", None),
                                                            (2, "working", None)))]
    for module in (core, reference):
        assert module.photo_current(jobs, 1, {"description"}, {"done"}) is jobs[1]


def test_video_fields_and_repeated_request():
    same("video_request", {"source_media_id": "id", "prompt": "a\r\nb\rc", "seed": "", "seconds": 0})
    for quality in ("native", "other"):
        for options in ({"format": "video_native"}, {}, {"fixed_seconds": 10}):
            same("video_profile", SimpleNamespace(quality=quality, smooth=True, seconds=4), options)
    row = dict(chain=None, prompt="кадр", prompt_source="auto", model="m", smooth=1, quality="q", seconds=5,
               sequence_seconds=12, assembled_seconds=5)
    same("video_repeat", row)
    assert same("video_segment", row) == (10, 2, 2)
    assert same("video_segment", row | {"sequence_seconds": 10}) == (10, 0, 10)
    for video in (None, '{"arguments":{"seed":23,"quality":"720p"}}'):
        assert "seed" not in same("video_arguments", row | dict(video=video, requested_model="source"), 12)
    for error in ({"message": "я" * 301}, None, "upstream"):
        same("video_error", {"error": error, "detail": "unknown"})
    for length in ("0", "42", "1" * 11, "-4", "١"):
        for encoding in ("identity", "gzip"):
            same("video_download", {"content-length": length, "content-encoding": encoding})


def test_round_robin_respects_pauses_slots_and_original_rows():
    rows = [dict(id=str(i), connection_id=key, created=i // 2) for i, key in enumerate((1, 2, 1, 3, None, 4))]
    for newer in (False, True):
        same("gallery_page", rows, 3, newer)
    pausing = {1: 20, 2: 10, 4: 11}
    pauses = pausing.copy()
    turns, expected = count(), count()
    for now in (10, 11, 12, 21):
        actual = core.video_poll(rows, pauses, {3: True}, 3, turns, now)
        assert actual == reference.video_poll(rows, pausing, {3: True}, 3, expected, now)
        assert pauses == pausing and len(actual) == 2
        assert all(row is rows[int(row["id"])] for _, group in actual for row in group)
