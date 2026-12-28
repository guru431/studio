"""Блоки диапазонов и ZIP, очередь удаления, задания фото и видеошлюза."""
from io import BytesIO
from pathlib import PurePosixPath
from types import SimpleNamespace as Record

import pytest

from studio_native import core, reference


def same(name, *args):
    value = getattr(core, name)(*args)
    assert value == getattr(reference, name)(*args)
    return value


def test_media_stream_never_exceeds_range_and_only_archive_requires_full_read():
    for backend in (core, reference):
        stream = BytesIO(b"abcdefghij")
        stream.seek(2)
        assert list(backend.MediaBlocks(stream, 5, 2, True)) == [b"cd", b"ef", b"g"]
        assert stream.tell() == 7
        assert list(backend.MediaBlocks(stream, 7, 5, False)) == [b"hij"]
        stream.seek(7)
        reader = backend.MediaBlocks(stream, 7, 5, True)
        assert next(reader) == b"hij"
        with pytest.raises(OSError, match="файл стал короче"):
            next(reader)
        assert list(reader) == []
        assert list(backend.MediaBlocks(stream, 0, 4, True)) == []


def test_media_write_read_and_purge_agree_on_thumbnail_and_temporaries():
    directory = PurePosixPath("store")
    row = dict(id="id", rel_path="u1/2026/12/id.png", has_thumb=True, mime="image/png")
    full = same("media_file", directory, row, False)
    thumb = same("media_file", directory, row, True)
    assert thumb == full.with_name("id.thumb.webp")
    assert same("media_file", directory, dict(row, has_thumb=False), True) == full
    parts = same("media_parts", full, "id", b"png", b"webp")
    assert parts[0][0] == same("media_temporary", full)
    assert same("media_parts", full, "id", b"png", None) == parts[:1]
    assert same("media_cleanup_paths", directory, "id", row["rel_path"]) == (
        full, thumb, parts[0][0], parts[1][0])
    assert same("media_delivery_mime", row, thumb.name, False) == "image/webp"
    assert same("media_delivery_mime", row, thumb.name, True) == "application/octet-stream"

    def remove(ident, path):
        if ident == "b":
            raise PermissionError(path)

    assert same("media_remove_batch", [("a", "1"), ("b", "2"), ("c", "3")], remove) == [("b", "2")]
    for uid in (0, 17, None):
        query, params = same("media_purge_query", uid)
        assert query.count("?") == len(params)
    same("media_usage_query", 17, "docx")


def test_gallery_series_keeps_order_state_and_detaches_cancelled_file():
    body = Record(size="original", mask_media_id=None, prompt="тест", strength=0.1)
    assert same("photo_input_error", body, None, None, "нет фото")[1] == 422
    body.mask_media_id = "mask"
    assert same("photo_input_error", body, None, b"mask", "нет фото") == ("нет фото", 422)
    assert same("photo_input_error", body, b"image", b"mask", "нет фото")[1] == 400
    common = dict(image=b"image", user_id=4, model="m", source_media_id="s")
    jobs = same("photo_batch", Record, ["a", "b"], [0, 1], [None, .4], 99., body, common)
    assert jobs[1].state == "queued" and jobs[1].strength == .4 and jobs[0].strength == .1
    assert same("photo_need_input", Record(resumed=True, image=None, source_media_id="file"))
    job = jobs[1]
    job.media_id, job.finished_at = "f", 100.
    assert same("photo_history", job, {"translation"}, job.detail)[-1] is False
    assert same("photo_history", job, {"translation"}, "restart")[-1] is True
    assert same("photo_history", Record(kind="translation"), {"translation"}, "restart") is None
    words = {"description": ("описание готово",)}
    job.conn = Record(kind="srvllm")
    job.kind, job.options = "description", {}
    assert same("photo_release_plan", job, False, words, words) == ("описание готово", None, True)
    for backend in (reference, core):
        cancelled = Record(**vars(job), description="описание")
        assert backend.photo_cancelled_media(cancelled) == "f"
        assert cancelled.media_id is None and cancelled.description is None
        backend.photo_done_cancelled(cancelled, "описание готово — карта освобождена", words)
        assert (cancelled.state, cancelled.detail) == ("cancelled", "отменено — карта освобождена")


def test_gallery_queries_and_video_handoff_do_not_lose_scope_or_partial_state():
    same("photo_variants", 3, "s", "i", 30)
    for kind in ("image", "media", "video"):
        assert same("gallery_chain_query", kind, "id", 3)[1] == ("id", 3)
    assert same("gallery_purge_ids", dict(media_id="s", source_media_id="s", mask_media_id=None), True) == {"s"}
    body = Record(seed=None, prompt=" тест ", seconds=5, quality="fast", smooth=False)
    chosen, seed, prompt, form = same("video_submission", body, "m", lambda cap: cap - 1)
    assert chosen and seed == 2**32 - 1 and prompt == "тест"
    video = dict(form, id="video_" + "a" * 24, smooth=False, prompt_source="given", created_at=100)
    assert same("video_pick", [video], form, 101., 1., lambda _: None) == video
    assert same("video_pick", [video, video], form, 101., 1., lambda _: None) is None
    assert same("video_pick", [video], form, 101., 1., lambda _: (1,)) is None
    for remote in (None, {"source_media_id": "id"}, {"source_media_id": None}):
        same("video_repeat_limit", remote, 1000)
    active, where = ("queued", "in_progress"), "state IN ('queued', 'in_progress')"
    same("video_bind", "id", video["id"], video, active, where)
    row = dict(video, state="queued", progress=5, detail="запуск", gateway_id=video["id"])
    same("video_progress", row, {"status": "completed", "progress": 101}, active, where)
    sql, args = same("video_checkpoint", row, "file", 10, 5, seed, "отправляю", where)
    assert sql.count("?") == len(args) and args[-1] == video["id"]
    same("video_watch", 5., 1000., 60., where)
    for status in (200, 206, 401, 403, 404, 502):
        same("video_request_state", status, status == 200)
