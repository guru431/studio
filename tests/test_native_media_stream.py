"""Блоки диапазонов и ZIP, очередь удаления, задания фото и видеошлюза."""
from io import BytesIO
from pathlib import PurePosixPath
from types import SimpleNamespace as Record

import pytest

from studio_native import core


def test_media_stream_never_exceeds_range_and_only_archive_requires_full_read():
    stream = BytesIO(b"abcdefghij")
    stream.seek(2)
    assert list(core.MediaBlocks(stream, 5, 2, True)) == [b"cd", b"ef", b"g"]
    assert stream.tell() == 7
    assert list(core.MediaBlocks(stream, 7, 5, False)) == [b"hij"]
    stream.seek(7)
    reader = core.MediaBlocks(stream, 7, 5, True)
    assert next(reader) == b"hij"
    with pytest.raises(OSError, match="файл стал короче"):
        next(reader)
    assert list(reader) == []
    assert list(core.MediaBlocks(stream, 0, 4, True)) == []


def test_media_write_read_and_purge_agree_on_thumbnail_and_temporaries(golden):
    directory = PurePosixPath("store")
    row = dict(id="id", rel_path="u1/2026/12/id.png", has_thumb=True, mime="image/png")
    full = golden(core.media_file, directory, row, False)
    thumb = golden(core.media_file, directory, row, True)
    assert thumb == full.with_name("id.thumb.webp")
    assert core.media_file(directory, dict(row, has_thumb=False), True) == full
    parts = golden(core.media_parts, full, "id", b"png", b"webp")
    assert parts[0][0] == golden(core.media_temporary, full)
    assert core.media_parts(full, "id", b"png", None) == parts[:1]
    assert core.media_cleanup_paths(directory, "id", row["rel_path"]) == (
        full, thumb, parts[0][0], parts[1][0])
    assert core.media_delivery_mime(row, thumb.name, False) == "image/webp"
    assert core.media_delivery_mime(row, thumb.name, True) == "application/octet-stream"

    def remove(ident, path):
        if ident == "b":
            raise PermissionError(path)

    assert core.media_remove_batch([("a", "1"), ("b", "2"), ("c", "3")], remove) == [("b", "2")]
    for uid in (0, 17, None):
        query, params = golden(core.media_purge_query, uid)
        assert query.count("?") == len(params)
    golden(core.media_usage_query, 17, "docx")


def test_gallery_series_keeps_order_state_and_detaches_cancelled_file(golden):
    body = Record(size="original", mask_media_id=None, prompt="тест", strength=0.1)
    assert golden(core.photo_input_error, body, None, None, "нет фото")[1] == 422
    body.mask_media_id = "mask"
    assert core.photo_input_error(body, None, b"mask", "нет фото") == ("нет фото", 422)
    assert golden(core.photo_input_error, body, b"image", b"mask", "нет фото")[1] == 400
    common = dict(image=b"image", user_id=4, model="m", source_media_id="s")
    jobs = golden(core.photo_batch, Record, ["a", "b"], [0, 1], [None, .4], 99., body, common)
    assert jobs[1].state == "queued" and jobs[1].strength == .4 and jobs[0].strength == .1
    assert golden(core.photo_need_input, Record(resumed=True, image=None, source_media_id="file"))
    job = jobs[1]
    job.media_id, job.finished_at = "f", 100.
    assert golden(core.photo_history, job, {"translation"}, job.detail)[-1] is False
    assert golden(core.photo_history, job, {"translation"}, "restart")[-1] is True
    assert core.photo_history(Record(kind="translation"), {"translation"}, "restart") is None
    words = {"description": ("описание готово",)}
    job.conn = Record(kind="srvllm")
    job.kind, job.options = "description", {}
    assert core.photo_release_plan(job, False, words, words) == ("описание готово", None, True)
    cancelled = Record(**vars(job), description="описание")
    assert core.photo_cancelled_media(cancelled) == "f"
    assert cancelled.media_id is None and cancelled.description is None
    core.photo_done_cancelled(cancelled, "описание готово — карта освобождена", words)
    assert (cancelled.state, cancelled.detail) == ("cancelled", "отменено — карта освобождена")


def test_gallery_queries_and_video_handoff_do_not_lose_scope_or_partial_state(golden):
    golden(core.photo_variants, 3, "s", "i", 30)
    for kind in ("image", "media", "video"):
        assert golden(core.gallery_chain_query, kind, "id", 3)[1] == ("id", 3)
    assert core.gallery_purge_ids(dict(media_id="s", source_media_id="s", mask_media_id=None), True) == {"s"}
    body = Record(seed=None, prompt=" тест ", seconds=5, quality="fast", smooth=False)
    chosen, seed, prompt, form = golden(core.video_submission, body, "m", lambda cap: cap - 1)
    assert chosen and seed == 2**32 - 1 and prompt == "тест"
    video = dict(form, id="video_" + "a" * 24, smooth=False, prompt_source="given", created_at=100)
    assert core.video_pick([video], form, 101., 1., lambda _: None) == video
    assert core.video_pick([video, video], form, 101., 1., lambda _: None) is None
    assert core.video_pick([video], form, 101., 1., lambda _: (1,)) is None
    for remote in (None, {"source_media_id": "id"}, {"source_media_id": None}):
        golden(core.video_repeat_limit, remote, 1000)
    active, where = ("queued", "in_progress"), "state IN ('queued', 'in_progress')"
    golden(core.video_bind, "id", video["id"], video, active, where)
    row = dict(video, state="queued", progress=5, detail="запуск", gateway_id=video["id"])
    golden(core.video_progress, row, {"status": "completed", "progress": 101}, active, where)
    sql, args = golden(core.video_checkpoint, row, "file", 10, 5, seed, "отправляю", where)
    assert sql.count("?") == len(args) and args[-1] == video["id"]
    golden(core.video_watch, 5., 1000., 60., where)
    for status in (200, 206, 401, 403, 404, 502):
        golden(core.video_request_state, status, status == 200)
