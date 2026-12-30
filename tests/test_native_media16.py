"""Контракты галереи, очередей речи, правок расшифровок, захвата OCR и отмены перевода."""
import asyncio
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import images
import mcp_sections
import ocr
import speeches
import transcripts
import translate
import translate_text
import videos
import voices
from studio_native import core


def test_stopping_photo_series_releases_files_and_marks_single_restart(monkeypatch):
    stored = []
    monkeypatch.setattr(images, "_store", lambda job: stored.append((job.id, job.state, job.detail)))
    monkeypatch.setattr(images.clock, "NOW", lambda: 25.0)
    items = [images.Job(str(i), 7, None, "model", "text", "512x512", 0, 10.0, image=b"png",
                        mask=b"mask", resumed=bool(i)) for i in range(2)]
    core.photo_bind_series(items, None)
    for job in items:
        assert job.series is items
        with pytest.raises(asyncio.CancelledError), job:
            raise asyncio.CancelledError
        assert job.image is job.mask is None and not job.prompt and job.finished_at == 25
    assert stored == [("0", "error", images.RESTARTING), ("1", "error", images.INTERRUPTED)]


def test_old_video_download_cannot_erase_new_progress():
    active = {}
    with core.VideoTransfer("id", {"content-length": "5"}, active, 4) as transfer:
        transfer.accept(b"abc")
        with pytest.raises(videos.TooBig):
            transfer.accept(b"de")
        assert active["id"] == {"received": 3, "total": 5}
        active["id"] = {"received": 1}
    assert active["id"] == {"received": 1}
    with pytest.raises(videos.EmptyContent), core.VideoTransfer("id", {}, active, 4) as transfer:
        transfer.finish()
    assert not active


def test_lost_video_submission_never_adopts_a_manual_seed():
    failure = HTTPException(502, {"code": "gateway", "message": "отказ"})
    candidate = {"id": "candidate"}
    answer, error = core.video_submission_result(1, {}, failure, True, False, candidate)
    assert answer == {} and error.detail["message"].endswith(videos.LOST_MANUAL)
    assert core.video_submission_result(1, {}, failure, True, True, candidate) == (candidate, None)


def test_dubbing_shortens_only_the_oversized_cue_without_shifting_its_neighbors():
    cues = [(100, 1100, "Один"), (1200, 1700, "Достаточно длинная реплика"), (2000, 3000, "Три")]
    groups = core.DubbingText(cues, "ru")

    def render(key, **params):
        return "коротко" if key == "dub_shorten_system" else params["text"]

    assert groups.next_shortening(cues, 100, render, ValueError) == (cues[1][2], "коротко")
    groups.accept_shortening("Два")
    assert groups.next_shortening(cues, 100, render, ValueError) is None
    assert groups.translated == [cues[0], (1200, 1700, "Два"), cues[2]]


def test_audio_queues_keep_separate_files_and_discard_only_new_outputs(caplog):
    task = speeches.Job("a", 7, None, "model", "voice", "личные данные")
    task.files.append("voice.wav")
    recording = transcripts.Job("b", 7, None, "model", "input", listen_media_id="existing")
    assert not recording.files and recording.playback_name([{}]) is None
    with core.AudioExecution(task) as speech:
        raise RuntimeError("личные данные")
    assert speech.outcome == ("error", "сбой службы: RuntimeError", {})
    assert task.text == "" and "личные данные" not in caplog.text
    recording.files.append("minutes")
    with core.AudioExecution(recording) as result:
        recording.playback_name([])
    assert result.outcome == ("error", "в записи не распознано ни слова", {})
    assert result.discard("copy") == ["copy", "minutes"]
    result.outcome = ("done", "готово", {})
    assert result.discard("copy") == []


def test_audio_shutdown_does_not_consume_runner_cancellation():
    job = transcripts.Job("id", 1, None, "model", "source")
    with pytest.raises(asyncio.CancelledError), core.AudioExecution(job) as runner:
        raise asyncio.CancelledError
    assert runner.outcome == ("error", transcripts.INTERRUPTED, {})
    job.by_user = True
    with core.AudioExecution(job) as user:
        raise asyncio.CancelledError
    assert user.outcome == ("cancelled", "отменено", {})


def test_speech_submission_rechecks_chat_state_after_tool_wait(monkeypatch):
    states = iter(("done", "working"))
    checks = []
    monkeypatch.setattr(speeches.operations, "check", checks.append)
    monkeypatch.setattr(speeches, "_row", lambda *_: dict(chat_id="chat", state=next(states)))
    monkeypatch.setattr(speeches, "_room", lambda *_: None)
    monkeypatch.setattr(mcp_sections, "media_source_header", lambda _: SimpleNamespace(voice_id=None))
    monkeypatch.setattr(mcp_sections, "pin_media_source", lambda *_: dict(arguments={}, tool="say"))
    body = speeches.SpeechIn(chat_id="chat", text="Тест", voice="voice")
    plan = core.SpeechSubmission(7, body, None, "item")
    assert plan.source["tool"] == "say"
    with pytest.raises(HTTPException) as exc:
        plan.submit(None, 60)
    assert checks == [7, 7] and exc.value.detail["code"] == "running"


def test_scan_removal_reads_only_owned_files_before_cascade():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE scans(id PRIMARY KEY, user_id, source_media_id);
            CREATE TABLE scan_pages(scan_id REFERENCES scans(id) ON DELETE CASCADE, media_id);
            INSERT INTO scans VALUES ('s', 7, 'source'), ('other', 8, NULL);
            INSERT INTO scan_pages VALUES ('s', 'a'), ('s', NULL), ('s', 'a'), ('other', 'b');
        """)
        assert core.scan_discard_files(db, 8, "s") is None
        assert core.scan_discard_files(db, 7, "s") == {"source", "a"}
        assert [row[0] for row in db.execute("SELECT media_id FROM scan_pages")] == ["b"]


def test_scan_borrow_tracks_release_even_on_ordinary_failure(monkeypatch):
    for key in ("EXTERNAL", "LEASED", "RELEASING"):
        monkeypatch.setattr(ocr, key, {})
    conn = SimpleNamespace(base_url="local", owner_id=7)
    held = core.ScanBorrow("key", 7)
    with pytest.raises(ocr.OcrError), held:
        held.acquired(conn)
        assert ocr.EXTERNAL == {"key": 7} and not ocr.RELEASING
        raise ocr.OcrError("отказ")
    assert held.releasing and ocr.RELEASING == {"key": 7} and not ocr.EXTERNAL
    held.released()
    stopped = core.ScanBorrow("other", 7)
    with pytest.raises(asyncio.CancelledError), stopped:
        raise asyncio.CancelledError
    assert not stopped.releasing and not ocr.EXTERNAL and not ocr.RELEASING
    assert ocr.LEASED == {"local": conn}


def test_document_runner_exit_keeps_replacement_and_isolates_request_policy(monkeypatch):
    monkeypatch.setattr(ocr, "RUNNERS", {})
    monkeypatch.setattr(translate, "RUNNERS", {})
    restricted = ocr.lock_policy.RESTRICTED
    before = restricted.get()

    async def scenario():
        task = asyncio.current_task()
        restricted.set(frozenset({"photo"}))
        ocr.RUNNERS[7] = task
        with core.DocumentRunner(7, None):
            assert not restricted.get()
        assert not ocr.RUNNERS
        replacement = object()
        translate.RUNNERS[7, "file"] = task
        with pytest.raises(asyncio.CancelledError), core.DocumentRunner(7, "file"):
            translate.RUNNERS[7, "file"] = replacement
            raise asyncio.CancelledError
        assert translate.RUNNERS[7, "file"] is replacement

    asyncio.run(scenario())
    assert restricted.get() == before


def test_translation_cancel_before_start_and_during_child_request():
    async def scenario():
        job = translate.Job("t", 7, None, "model", cancel=True)
        closed = asyncio.Event().wait()
        with pytest.raises(translate._Cancelled):
            await translate._abortable(job, closed)
        assert closed.cr_frame is None and job.request is None
        job.cancel = False
        started = asyncio.Event()

        async def hold():
            started.set()
            await asyncio.Event().wait()

        work = asyncio.create_task(translate._abortable(job, hold()))
        await started.wait()
        job.cancel = True
        job.request.cancel()
        with pytest.raises(translate._Cancelled):
            await work
        assert job.request is None
        job.cancel = False
        started.clear()
        work = asyncio.create_task(translate._abortable(job, hold()))
        await started.wait()
        job.cancel = True
        work.cancel()
        with pytest.raises(asyncio.CancelledError):
            await work
        assert job.request is None

    asyncio.run(scenario())


def test_translation_cut_requeues_whole_batch_and_drops_cancelled_reply(monkeypatch):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE translations(id, state, detail, done_parts);
            INSERT INTO translations VALUES('t', 'working', '', 0);
            CREATE TABLE translation_parts(translation_id, n, source, box, state, text, detail);
            INSERT INTO translation_parts VALUES('t', 1, 'a', '[]', 'waiting', NULL, NULL),
                                                ('t', 2, 'b', '[]', 'waiting', NULL, NULL);
        """)
        job = translate.Job("t", 7, None, "model")
        pending = core.TranslationRun(db, job, dict(kind="photo", name="photo.png", parts=2), translate_text)
        monkeypatch.setattr(translate, "_attempt", lambda _, text, origin, lang, blocks: (text, blocks))
        monkeypatch.setattr(translate, "_chunk", lambda _, text, origin, lang, context: (text, context))
        assert pending.dispatch(db, job, "en", "ru") == ("[1] a\n[2] b", True)
        pending.reply(db, job, translate_text.Cut())
        assert pending.dispatch(db, job, "en", "ru") == ("a", "")
        job.cancel = True
        with pytest.raises(translate._Cancelled):
            pending.reply(db, job, "ответ")
        assert db.execute("SELECT COUNT(*) FROM translation_parts WHERE state='waiting'").fetchone()[0] == 2
        job.cancel = False
        with pytest.raises(translate_text.TranslateError, match="кусок 1 из 2") as exc:
            pending.reply(db, job, translate_text.Cut("обрыв"))
        assert isinstance(exc.value.__cause__, translate_text.Cut)


def test_vtt_upload_and_bilingual_export_keep_cue_timing(monkeypatch):
    original = b"WEBVTT\n\n00:01.000 --> 00:04.500\nNow\n"
    upload = core.TranslationUpload("captions.vtt", original)
    data, mime, (text, pages, blocks) = upload.unpack(original, upload.reader(7), False)
    assert upload.stored == "captions.srt" and mime == translate.chat.DOC_MIME[".srt"]
    assert pages is None and text == blocks[0]["source"] == "Now"
    monkeypatch.setattr(translate, "joined", lambda _: "Сейчас")
    row = dict(id="t", name=upload.stored, state="done", kind="file", has_layout=True, scan_id=None,
               source_media_id="src", detected_lang=None, source_lang="en", result_lang="ru")
    plan = core.TranslationExport(row, "bilingual_srt", "ru")
    body, media_type, headers = plan.render(data, [("Now", "Сейчас")])
    assert media_type == mime and headers["Cache-Control"] == "no-store"
    assert "00:00:01,000 --> 00:00:04,500" in body.decode()
    assert "Now" in body.decode() and "Сейчас" in body.decode()


def test_voice_revision_conflict_rolls_back_without_save(monkeypatch):
    monkeypatch.setattr(voices.operations, "check", lambda uid: None)
    monkeypatch.setattr(voices, "_samples", lambda *_: [])
    monkeypatch.setattr(voices, "_row", lambda *_: dict(name="test", media_id="current"))
    body = voices.BatchIn(name="Voice", revision="obsolete", samples=[{"id": "sample", "text": "test"}], selected=0)
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        with pytest.raises(HTTPException) as exc:
            core.voice_commit_batch(db, 3, "id", body, None, None)
        assert exc.value.status_code == 409 and exc.value.detail["code"] == "changed"
        assert not db.in_transaction


def test_edit_rereads_owner_after_wait_and_restores_original_search_text(monkeypatch):
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE transcripts(id, user_id, name, edits, text, state, result_media_id, legacy);
            INSERT INTO transcripts VALUES('t', 7, 'Старая.wav', NULL, 'Текст', 'done', 'src', 0);
        """)

        def lookup(uid, tid):
            row = db.execute("SELECT * FROM transcripts WHERE user_id = ? AND id = ?", (uid, tid)).fetchone()
            if row is None:
                raise HTTPException(404)
            return row

        monkeypatch.setattr(transcripts, "_row", lookup)
        monkeypatch.setattr(transcripts, "_out", lambda row, segments: (row, segments))
        body = transcripts.EditIn(name="Новая", texts={"0": "Заменили"})
        result = dict(segments=[dict(start=0, end=1, speaker="a", text="Текст")])
        assert core.transcript_edit_request(db, 7, "t", body)[1]
        with pytest.raises(HTTPException):
            core.recording_edit(db, 8, "t", body, result["segments"])
        assert lookup(7, "t")["name"] == "Старая.wav"
        core.recording_edit(db, 7, "t", body, result["segments"])
        assert lookup(7, "t")["name"] == "Новая.wav" and lookup(7, "t")["text"] == "Заменили"
        row, shown = core.transcript_reset(db, 7, "t", result)
        assert row["edits"] is None and row["text"] == shown[0]["text"] == "Текст"
