"""Страницы ленты, отмена серии и срок выдачи текста."""
from types import SimpleNamespace

import pytest

from studio_native import core


def test_scoped_gallery_pages_and_mcp_lookups(golden):
    for model in (None, "", "test-model"):
        for after, ident in ((None, None), (0.0, ""), (8.5, "a")):
            golden(core.gallery_filters, model, after, ident)
    with pytest.raises(ValueError, match="after и after_id"):
        core.gallery_filters(None, 1, None)
    for video in (False, True):
        for status in (False, True):
            query, args = golden(core.gallery_mcp_query, 10, "id", video, status)
            assert "j.user_id = ?" in query and args[0] == 10 and query.count("?") == len(args)


def test_photo_cancel_only_changes_live_jobs_and_drops_queued_inputs(golden):
    class Task:
        def done(self):
            return False

    def cancel(api):
        jobs = [SimpleNamespace(state=state, user_id=2, image=b"raw", mask=b"png", prompt="text") for state
                in ("working", "queued", "done")]
        task = Task()
        api.photo_bind_series(jobs, task)
        assert all(job.series is jobs and job.task is task for job in jobs)
        assert api.photo_tasks(jobs) == {task}
        assert not api.photo_tasks(jobs, 1)
        changes = [api.photo_cancel(job, "cancel", lambda: 5.0) for job in jobs]
        assert jobs[1].image is jobs[1].mask is None
        assert jobs[2].image == b"raw"
        return changes, [vars(job) | {"series": None, "task": None} for job in jobs]

    golden.check("cancel", cancel(core))


def test_photo_text_limit_delivery_and_release(golden):
    words = {"description": ("ok", "gone", "empty"), "translation": ("ok", "gone", "none")}

    def run(api, body, kind):
        job = SimpleNamespace(description=None, delivered_at=None, kind=kind, description_started=True, state="working")
        error = api.photo_accept_text(job, body, words)
        ready = api.photo_deliver(job, lambda: 10)
        assert api.photo_deliver(job, lambda: 20) == ready
        wait = api.photo_release_wait(job, words.keys(), not error, 1, 60)
        job.state = "cancelling"
        cancelled = api.photo_release_wait(job, words.keys(), True, 1, 60)
        labels = {}
        selected = api.photo_release_ocr({"a": {"label": "first"}}, {"a": {}}, labels)
        return error, ready, vars(job), wait, cancelled, selected, labels

    for kind in words:
        for reason in ("length", "stop"):
            for text in ("", " Текст "):
                body = {"choices": [{"message": {"content": text}, "finish_reason": reason}]}
                golden.check("run", run(core, body, kind))


def test_legacy_video_parents_repeat_and_mcp_chain(golden):
    rows = [{"source_media_id": mid, "chain": chain, "media_id": i} for i, (mid, chain)
            in enumerate((("x", None), ("x", None), (None, None), ("z", None), ("a", "[]")))]
    assert sorted(core.video_sources(rows)) == ["x", "z"]
    golden(core.video_ancestors, rows)
    assert core.video_repeat_items(rows + [None], lambda r: r["media_id"], "message") == {'items': [0, 1, 2, 3, 4], 'message': 'message'}
    for result in (None, {}, {"video": {"source_media_id": "id"}}):
        golden(core.video_repeat_source, {"history": {"id": "job", "result": result}})

    def chain(api):
        out = dict(id="v", prompt="x", prompt_source="given", seconds=5, quality="fast", created=2, media_id="f")
        annotated = [{"kind": "upload"}]
        api.video_mcp_chain(out, annotated)
        assert len(annotated) == 1
        return out

    golden.check("chain", chain(core))
