"""Контракты потока записи, одиночного распознавания и повторного перевода."""
import io
import os
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import media
import media_library
import media_spool
import ocr
import translate
import translate_text
from studio_native import core


def test_numbered_retry_keeps_every_part_until_its_own_answer():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE translations(id, state, detail, done_parts);
            INSERT INTO translations VALUES('t', 'working', '', 0);
            CREATE TABLE translation_parts(translation_id, n, source, box, state, text, detail);
            INSERT INTO translation_parts VALUES('t', 1, 'a', '[]', 'waiting', NULL, NULL),
                                                ('t', 2, 'b', '[]', 'waiting', NULL, NULL),
                                                ('t', 3, 'c', '[]', 'waiting', NULL, NULL);
        """)
        job = translate.Job("t", 5, None, "model")
        run = core.TranslationRun(db, job, dict(kind="photo", name="photo.png", parts=3), translate_text)
        assert not run.plain
        assert run.request(db, job) == (True, "[1] a\n[2] b\n[3] c", "")
        assert run.accept(db, job, "[1] один\n[3] три") == (1, 3)
        assert db.execute("SELECT done_parts FROM translations").fetchone()[0] == 0
        assert run.request(db, job) == (False, "a", "")
        assert run.accept(db, job, "первый") is None
        assert run.request(db, job) == (False, "b", "")
        assert run.failure(db, job, ValueError("сбой")) == "кусок 2 из 3: сбой"
        assert [tuple(row) for row in db.execute("SELECT state,text,detail FROM translation_parts ORDER BY n")] == [
            ("done", "первый", None), ("failed", None, "сбой"), ("waiting", None, None)]
        assert db.execute("SELECT done_parts FROM translations").fetchone()[0] == 1


def test_scan_progress_uses_document_order_and_persists_only_reviewed_pages():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE scans(id, state, detail, done_pages);
            INSERT INTO scans VALUES('s', 'working', '', 1);
            CREATE TABLE scan_pages(scan_id, n, state, media_id, text, detail, recognized, boxes);
            INSERT INTO scan_pages VALUES('s', 7, 'layer', NULL, 'title', NULL, NULL, NULL),
                                         ('s', 8, 'waiting', NULL, NULL, NULL, NULL, NULL),
                                         ('s', 9, 'waiting', NULL, NULL, NULL, NULL, NULL);
        """)
        row = dict(id="s", name="скан.pdf", pages=3)
        job = ocr.Job("s", 1, None)
        stem, pending, review = core.scan_page_plan(db, row, False)
        assert stem == "скан"
        assert [stage for _, stage in pending] == ["распознаю · стр. 2 из 3", "распознаю · стр. 3 из 3"]
        core.scan_record_answer(db, job, 8, review, None, None)
        core.scan_record_answer(db, job, 9, review, None, ("исходник", "проверить", "итог"))
        assert review.fresh == {9}
        assert db.execute("SELECT done_pages FROM scans").fetchone()[0] == 3
        assert [tuple(item) for item in db.execute("SELECT state,text,recognized FROM scan_pages ORDER BY n")] == [
            ("layer", "title", None), ("blank", None, None), ("done", "итог", "исходник")]
        assert core.scan_page_plan(db, row, True)[1] == []


def test_document_reader_keeps_lock_separate_from_missing(monkeypatch, tmp_path):
    def locked(*_):
        raise HTTPException(423, {"message": "закрыто"})

    monkeypatch.setattr(media, "path", locked)
    with pytest.raises(HTTPException) as exc:
        core.document_media_path(3, "id", True)
    assert exc.value.status_code == 423
    with pytest.raises(ocr.OcrError, match="закрыто"):
        core.document_media_path(3, "id", False)
    with pytest.raises(HTTPException) as exc:
        core.document_media_bytes(tmp_path / "missing", True)
    assert (exc.value.status_code, exc.value.detail["code"]) == (409, "gone")
    with pytest.raises(ocr._Missing):
        core.document_media_bytes(tmp_path / "missing", False)


def test_repeat_after_disk_wait_rechecks_session_before_reader(monkeypatch):
    def locked(request):
        raise HTTPException(423)

    monkeypatch.setattr(translate.auth, "recheck", locked)
    with pytest.raises(HTTPException) as exc:
        core.translation_repeat_file(1, {"kind": "file"}, object(), object(), (None, None, None),
                                     ("body", None, None))
    assert exc.value.status_code == 423


def test_abort_removes_published_file_and_close_on_checksum_error(tmp_path):
    target = tmp_path / "nested" / "part"
    stream = core.MediaStreamWriter(target, 4)
    stream.prepare()
    stream.open(open)
    stream.write(b"ab", media.TooBig)
    stream.write(b"cd", media.TooBig)
    stream.close()
    assert stream.publish(os.replace) == 4
    assert target.read_bytes() == b"abcd"
    stream.abort()
    assert not list(target.parent.iterdir())

    class Damaged(io.BytesIO):
        def read(self, size):
            raise OSError("read")

    file = Damaged(b"xyz")
    with pytest.raises(OSError):
        core.media_open_archive(target, 2, False, lambda path: file, open)
    assert file.closed


def test_worker_keeps_retry_state_local_to_one_command(tmp_path):
    status = {}
    job = SimpleNamespace(status=status, path=tmp_path, save=lambda: None)
    options = {"saved_cookies": True}
    commands = core.WorkerCommands({"download": options}, "download", [["first"], ["second"]],
                                   {}, {}, {0: "archive"}, "binary")
    _, first, index, total = commands.current(job)
    assert (index, total, first["STUDIO_DOWNLOAD_ARCHIVE"]) == (0, 2, "archive")
    job.youtube_login = True
    job.download_error = "extractor"
    assert commands.completed(job, 1, "")
    commands.refreshed(job, "binary", 1, "")
    assert commands.current(job)[0] == ["first"]
    assert first["STUDIO_YOUTUBE_LOGIN"].endswith("cookies.txt")
    assert not commands.completed(job, 0, "")
    _, second, index, _ = commands.current(job)
    assert second == {} and index == 1 and status["progress"] == 50
    job.download_error = "extractor"
    assert commands.completed(job, 1, "")
    commands.refreshed(job, "new-binary", 1, "")
    assert commands.current(job)[1]["STUDIO_VERIFIED_YTDLP"] == "new-binary"
    assert not commands.completed(job, 0, "")
    assert commands.current(job) is None and not commands.failed and status["progress"] == 100


def test_library_index_failure_preserves_previous_files_and_releases_writer(tmp_path, monkeypatch):
    monkeypatch.delenv("STUDIO_MEDIA_DATA", raising=False)
    owner = 42
    job = dict(owner=owner, kind="download", created=10)
    old, new = tmp_path / "old", tmp_path / "new"
    for folder in (old, new):
        (folder / "output").mkdir(parents=True)
        (folder / "output" / "clip.mp4").write_bytes(folder.name.encode())
    assert media_library.publish(old, job, ["clip.mp4"])
    folder = media_library.directory(tmp_path, owner)
    initial = media_library.read(tmp_path, owner)
    original = media_spool.write

    def broken_index(path, value):
        if path.name == "index.json":
            raise OSError("index")
        original(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(media_spool, "write", broken_index)
        with pytest.raises(OSError, match="index"):
            media_library.publish(new, job, ["clip.mp4"])
    assert media_library.read(tmp_path, owner) == initial
    assert {file.name for file in folder.iterdir() if len(file.name) == 32} == set(initial)
    assert media_library.publish(new, job, ["clip.mp4"])
    assert not (folder / ".publishing.json").exists()
    files = media_library.read(tmp_path, owner)
    assert len(files) == 2 and {media_library.asset(tmp_path, owner, key)[0].read_bytes()
                                for key in files} == {b"old", b"new"}
