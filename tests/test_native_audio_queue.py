"""Очередь озвучки и расшифровок, повторы, ожидание и остановка."""
from types import SimpleNamespace

from studio_native import core, reference


def same(fn, *args):
    wanted = getattr(reference, fn)(*args)
    result = getattr(core, fn)(*args)
    assert result == wanted
    return result


def test_pending_time_and_drop_filters():
    for queued in (None, 0, 10):
        row = dict(id="r", user_id=4, queued=queued, created=7)
        for key in (None, "COALESCE(queued, created)"):
            same("audio_queue_ahead", row, key)
    for speech in (False, True):
        for sid, chat in ((None, None), ("only", "chat"), (None, "chat")):
            same("audio_queue_drop", speech, 4, sid, chat)


def test_submission_and_previous_sound():
    for conn, source in ((SimpleNamespace(id=5), None), (None, {"tool": "слух"})):
        plan = [("a", "1", 1, "a", 1), ("b", "2", 1.01, "a", 1)]
        rows = same("speech_insert", plan, 4, conn, "m", "v", "Голос", "ru", "queue", source)[1]
        assert rows[0][9] == 1 and rows[1][10] == "a"
        same("transcript_insert", "r", 4, conn, "модель", "a", "s", "queue", 2, None, "mp3", source)
        same("transcript_retry", "r", 4, conn, "модель", "ru", source, "queue", 3)
    old = {"previous": '{"state": "done", "text": "абв"}', "previous_media_id": "mp3"}
    for status in ("done", "error", "cancelled"):
        same("audio_finish", "r", status, "готово", 10., {"duration": 3}, old, "прежняя")
        same("audio_finish", "r", status, "готово", 10., {"text": "new"}, None, None)


def test_runner_epochs_and_interrupt():
    def simulate(lib):
        rows = [dict(id="a", user_id=3), dict(id="b", user_id=2), dict(id="c", user_id=3)]
        epochs = {}
        assert lib.audio_resume(rows, epochs, lambda u: (u, 5)) == {2, 3}
        jobs = {r["id"]: SimpleNamespace(**r, by_user=False, task=SimpleNamespace(done=lambda: False)) for r in rows}
        a = jobs["a"]
        assert lib.audio_active_jobs(jobs, 3, rows[:2]) == [a]
        assert lib.audio_active_jobs(jobs, None, None) == list(jobs.values())
        assert lib.audio_stop_plan([a], False) == ([a.task], [a.task]) and not a.by_user
        assert lib.audio_unstarted(jobs, a, "stop") == ("error", "stop")
        assert lib.audio_stop_plan([a], True) == ([a.task], [a.task])
        assert lib.audio_stop_plan([a], True) == ([], [a.task])
        assert lib.audio_unstarted(jobs, a, "stop") == ("cancelled", "отменено")
        assert lib.audio_unstarted({}, a, "stop") is None
        return epochs

    assert simulate(core) == simulate(reference)


def test_retry_limit_and_files():
    job = SimpleNamespace(id="t", user_id=4, files=["m"], listen_media_id="old")
    assert same("audio_wait", job, None, 1., 2, "текст") == 1
    assert job.stage == "жду карту · текст"
    assert same("audio_wait", job, 1., 2., 2, None) == 1
    assert same("audio_wait", job, 1., 3., 2, None) is None
    same("transcript_completed", job, "r", "new", 3, "text")
    row = dict(source_media_id="m", listen_media_id="", result_media_id=None)
    assert same("transcript_media", row, [{"media_id": "m"}, {"media_id": "e"}]) == {"m", "e"}


def test_initial_arguments_are_consumed_once():
    row = dict(id="x", source_media_id="source", listen_media_id="copy", language="ru", model="m")
    for lib in (core, reference):
        minutes, dubbing = {"x": "minutes"}, {"x": {"mode": "samples"}}
        args = lib.audio_initial(row, 5, None, None, 10., minutes, dubbing)
        assert args["minutes_kind"] == "minutes" and args["dubbing"]["mode"] == "samples"
        assert minutes == dubbing == {}
    same("audio_initial", dict(row, voice="v", text="t"), 4, None, None, None, None, None)
