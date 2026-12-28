"""Сверка очередей, кэшей и запуска аудио со штатными правилами Python."""
from types import SimpleNamespace as Record

import pytest

from studio_native import core, reference


def same(name, *args):
    value = getattr(core, name)(*args)
    assert value == getattr(reference, name)(*args)
    return value


def test_card_snapshot_skips_cloud_and_expires_cached_absence():
    def exercise(backend):
        entries = backend.CardEntries(lambda *row: row, lambda url: Record(host=url, port=None),
                                      lambda _conn, role: role == "local")
        conn = Record(base_url="example.test", kind="srvllm")
        for role in ("cloud", "local", None):
            entries("chat", "job", conn, "reply", None, "wait", 5., role)
        entries("task", "id", Record(kind="external"), "image", "m", "busy", 7.)
        assert len(entries.rows) == 2
        seen = []

        def fetch(*args):
            seen.append(args)
            return [] if len(seen) == 1 else [(60,), (20,)]

        cache = {}
        for now, expected in ((4., None), (6., None), (8., 40)):
            assert backend.card_median("photo", "m", {"photo": ("images", "model")}, cache,
                                       lambda: now, 4, fetch) == expected
        task, calls = object(), []

        def status():
            calls.append(1)
            return {("photo", 1): "busy"}

        tick, state = backend.card_tick(None, task, status, "photo", 1)
        assert state == "busy"
        assert backend.card_tick(tick, task, status, "photo", 2) == (None, None)
        assert backend.card_tick(tick, None, status, "photo", 1) == (None, "busy")
        assert len(calls) == 2
        return entries.rows, seen, cache

    assert exercise(core) == exercise(reference)
    assert same("card_mark", {}, "photo", {"finished": 1}, None) == {}


@pytest.mark.parametrize("columns, key", [("id, name, created", None), ("*", "COALESCE(queued, created)")])
def test_audio_queues_keep_user_epoch_sort_order_and_stage(columns, key):
    def exercise(backend):
        queue = backend.AudioDispatch(columns, key)
        epochs = {"item": (3, 5)}
        job = Record(id="item", stage="wait", stage_at=9.)
        claims = [queue.claim({"id": "item"}, epochs, 3, lambda uid: (uid, 7)) for _ in range(2)]
        assert not epochs and [claim[0] for claim in claims] == [(3, 5), (3, 7)]
        before = queue.stage(job)
        after = queue.stage(job, "читает", 12.)
        assert (job.stage, job.stage_at) == ("читает", 12.)
        return (claims, before, after, queue.eligible(), queue.pending(3, True), queue.pending(3, False),
                queue.count(3, "id"), queue.count(3, None), queue.row(3, "item"))

    assert exercise(core) == exercise(reference)


def test_audio_source_and_retry_preserve_mcp_selection_and_preexisting_grant():
    def get(uid, cid, *, gate):
        if not cid:
            raise LookupError()
        return uid, cid, gate

    row = {"connection_id": 7, "mcp_source": None}
    assert same("audio_source", row, 2, get, LookupError) == ((2, 7, False), None)
    row["connection_id"] = None
    assert same("audio_source", row, 2, get, LookupError) == (None, None)
    with pytest.raises(LookupError):
        core.audio_source(row, 2, get, ValueError)
    row["mcp_source"] = '{"tool":"asr"}'
    assert same("audio_source", row, 2, None, LookupError) == (None, {"tool": "asr"})
    assert same("transcript_retry_selection", row, {"language"}) == (True, {"tool": "asr"})
    assert same("transcript_retry_selection", row, {"model"}) == (False, None)
    assert same("audio_failure", ValueError("private"), "internal") == ("error", "сбой службы: ValueError", {})
    same("audio_failure", Record(detail={"message": "отказ"}), "http")


def test_speech_plan_live_parts_and_queued_restrictions():
    job = Record(conn=Record(kind="openai"), text="one two three four", files=["a", "b"], ready=1)
    assert same("speech_plan", job, {"voice": 1}, 300, 100, 8) == (False, ["one two", "three", "four"])
    job.task = Record(done=lambda: False)
    assert same("audio_running", job) and not same("audio_running", None)
    assert same("speech_piece", job, 2, 3) == "озвучиваю 2 из 3"
    for idx in (-1, 0, 1, 2**80):
        same("speech_current_part", job, idx)
    for state in ("working", "done", "queued"):
        row = dict(id="item", user_id=2, state=state, chat_id="group", detail="итог")
        same("speech_blocked", [row], {"done"})
        same("speech_edit_error", row, "another", {"done"})
        same("speech_pending", row, "item")
        same("transcript_display", row, {"item": job}, lambda _: "detail", lambda _: "queued")
    same("speech_translation_query", 2, "message")
    assert same("speech_read_route", {"cleaner_request": "yes"}, None) == (None, True)


def test_transcript_audio_preparation_and_search_queries():
    for playback, dubbing in ((None, None), ("id", None), (None, {"mode": "vot"})):
        job = Record(listen_media_id=playback, dubbing=dubbing)
        for seconds in (4., 5., 8.):
            same("transcript_prepare", job, seconds, 5., "stored", "small", "large")
    for rid in (None, "row"):
        same("transcript_legacy_query", rid)
        same("transcript_file_query", {"id": "row", "user_id": 1}, bool(rid))
    same("transcript_text_query", "id, user_id", "row")
    sql, args = same("transcript_attachment_query", "id", 1, "name", "mid", "😀 я", 2., "row")
    assert sql.count("?") == len(args) and args[-3] == 3
