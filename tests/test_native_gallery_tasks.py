"""Запуск серий, повтор по снимку и опрос подключений."""
from itertools import count
from types import SimpleNamespace

from studio_native import core


def test_photo_series_fields_and_snapshots(golden):
    for value in ("0", "16", "01", "001", "17", "١"):
        golden(core.photo_limit, value, 4, track=True)
    option = dict(format="upscale", capabilities=["mask", "custom"])
    assert golden(core.photo_choice, [(1, {}), (2, {"m": option})], "upscale", "custom", track=True) == (2, "m")
    for kind in ("srvllm", "api"):
        for features in (option, {}, {"capabilities": None}):
            golden(core.photo_support, kind, features, "seed", track=True)
    golden(core.photo_request, {"seed": "", "series": '{"count":2}'}, track=True)
    rows = golden(core.photo_variations, ["a", "b"], [0, 1], [None, .8], 123.0, .6, True, track=True)
    assert rows[0]["started"] > rows[1]["started"] and rows[1]["state"] == "queued"
    row = dict(id="a", user_id=1, prompt="тест", size="1x1", seed=4, created=2., kind="edit", strength=None,
               source_media_id="src", mask_media_id="mask")
    for scale, kind in ((None, "brush"), (2, "upscale")):
        values = golden(core.photo_recovered, row, 12, "model", "resume", scale, track=True)
        job = SimpleNamespace(**values, finished_at=None)
        assert golden(core.photo_status, job, 3.9, track=True)["elapsed"] == 1
        assert golden(core.photo_step, job, .5, None, False, track=True)["kind"] == kind
    assert golden(core.fit_brush, "PNG", 100, 100, (50, 50), 10000, track=True)
    assert not golden(core.fit_brush, "PNG", 100, 120, (50, 50), 12000, track=True)


def test_photo_contents_and_current_job(golden):
    for row in (None, {}, {"seed": False}, {"url": "https://example.org"},
                {"b64_json": "YQ==", "seed": 0}, {"b64_json": None, "url": "relative"}):
        golden(core.photo_result, {"data": [row]}, track=True)
    jobs = [SimpleNamespace(user_id=uid, kind="description", state=state, description=description, started=i)
            for i, (uid, state, description) in enumerate(((1, "working", None), (1, "done", "ok"), (1, "done", None),
                                                            (2, "working", None)))]
    assert core.photo_current(jobs, 1, {"description"}, {"done"}) is jobs[1]


def test_video_fields_and_repeated_request(golden):
    golden(core.video_request, {"source_media_id": "id", "prompt": "a\r\nb\rc", "seed": "", "seconds": 0}, track=True)
    for quality in ("native", "other"):
        for options in ({"format": "video_native"}, {}, {"fixed_seconds": 10}):
            golden(core.video_profile, SimpleNamespace(quality=quality, smooth=True, seconds=4), options, track=True)
    row = dict(chain=None, prompt="кадр", prompt_source="auto", model="m", smooth=1, quality="q", seconds=5,
               sequence_seconds=12, assembled_seconds=5)
    golden(core.video_repeat, row, track=True)
    assert golden(core.video_segment, row, track=True) == (10, 2, 2)
    assert golden(core.video_segment, row | {"sequence_seconds": 10}, track=True) == (10, 0, 10)
    for video in (None, '{"arguments":{"seed":23,"quality":"720p"}}'):
        assert "seed" not in golden(core.video_arguments, row | dict(video=video, requested_model="source"), 12, track=True)
    for error in ({"message": "я" * 301}, None, "upstream"):
        golden(core.video_error, {"error": error, "detail": "unknown"}, track=True)
    for length in ("0", "42", "1" * 11, "-4", "١"):
        for encoding in ("identity", "gzip"):
            golden(core.video_download, {"content-length": length, "content-encoding": encoding}, track=True)


def test_round_robin_respects_pauses_slots_and_original_rows(golden):
    rows = [dict(id=str(i), connection_id=key, created=i // 2) for i, key in enumerate((1, 2, 1, 3, None, 4))]
    for newer in (False, True):
        golden(core.gallery_page, rows, 3, newer, track=True)
    pauses = {1: 20, 2: 10, 4: 11}
    turns = count()
    for now in (10, 11, 12, 21):
        actual = core.video_poll(rows, pauses, {3: True}, 3, turns, now)
        golden.check("video_poll", actual)
        golden.check("pauses", pauses)
        assert len(actual) == 2
        assert all(row is rows[int(row["id"])] for _, group in actual for row in group)
