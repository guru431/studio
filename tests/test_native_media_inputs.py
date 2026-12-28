"""Контракты импорта, повторной проверки прав и файловой очереди двух реализаций."""
import errno
from contextlib import closing
from io import BytesIO
import sqlite3
from types import SimpleNamespace as Record
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from fastapi import HTTPException
from PIL import Image, ImageOps

from studio_native import core, reference


def test_spool_manifest_replace_collision_and_open_descriptors(tmp_path):
    for backend in (core, reference):
        path = tmp_path / "manifest.json"
        value = {"files": ["a", "б"], "size": 6}
        backend.spool_write(path, value, "one")
        assert backend.spool_read(path, None, backend.spool_open) == value
        assert backend.spool_log(path, backend.spool_open, 3) == path.read_bytes()[-3:]
        collision = tmp_path / ".tmp-two"
        collision.write_bytes(b"other")
        with pytest.raises(OSError):
            backend.spool_write(path, {}, "two")
        assert collision.read_bytes() == b"other"
        collision.unlink()
        with pytest.raises(TypeError):
            backend.spool_write(path, object(), "bad")
        assert backend.spool_read(path, None, backend.spool_open) == value
        path.unlink()
        assert backend.spool_read(path, value, backend.spool_open) is value
        with pytest.raises(OSError):
            backend.spool_open(tmp_path)
        assert not list(tmp_path.iterdir())


def test_worker_copy_stops_before_writing_an_unreserved_block(tmp_path):
    source, target, cancel = (tmp_path / name for name in ("source", "target", "cancel"))
    source.write_bytes(b"source")
    for backend in (core, reference):
        for stop, free, status in ((False, 7, "space"), (False, 8, ""), (True, 8, "cancelled")):
            if stop:
                cancel.touch()
            assert backend.worker_input_file(source, target, cancel, lambda _: Record(free=free), 2) == status
            assert target.read_bytes() == (b"" if status else b"source")
            target.unlink()
            cancel.unlink(missing_ok=True)

        def unavailable(*_):
            raise OSError(errno.EXDEV, "other volume")

        with pytest.raises(OSError) as exc:
            backend.library_link(source, target, tmp_path, 2, (unavailable, lambda _: Record(free=7), None),
                                 (errno.EXDEV,), errno.ENOSPC)
        assert exc.value.errno == errno.ENOSPC
        assert not target.exists()


def test_worker_stage_removes_only_the_new_failed_job(tmp_path):
    def fail(status, code, message):
        raise HTTPException(status, {"code": code, "message": message})

    for backend in (core, reference):
        removed = []
        spool = Record(prepare=lambda _: None, remove_job=removed.append)
        job = dict(owner=3, download={"saved_cookies": True})
        folder = tmp_path / "job"
        with pytest.raises(HTTPException) as exc:
            backend.worker_stage(folder, job, "queued", spool, lambda _: None, fail, None)
        assert exc.value.detail["code"] == "cookies" and removed == [folder]
        with pytest.raises(HTTPException) as exc:
            backend.worker_stage(folder, job, "queued", spool, None, fail, None)
        assert exc.value.status_code == 409 and removed == [folder]
        folder.rmdir()


def test_media_save_failure_discards_original_and_thumbnail(tmp_path):
    def refused(*_):
        raise OSError("refused")

    for backend in (core, reference):
        parts = backend.media_parts(tmp_path / "out.png", "out", b"full", b"thumb")
        with pytest.raises(OSError):
            backend.media_save_parts(tmp_path, parts, refused)
        assert not list(tmp_path.iterdir())


def test_scan_origin_visibility_and_external_route_rechecked():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE translations(id, user_id, deleted, scan_id, source_media_id)")
        db.execute("INSERT INTO translations VALUES ('t', 1, NULL, 's', NULL)")
        lock = Record(RESTRICTED=Record(get=lambda: {"ocr"}), scan_sections=lambda u, s: {"ocr"})
        cleaner = Record(is_external_url=lambda url: True, OCR_PRIVATE="closed")
        for backend in (core, reference):
            for uid, expected in ((2, 404), (1, 423)):
                with pytest.raises(HTTPException) as exc:
                    backend.document_visible(db, uid, "t", "*", True, lock, HTTPException)
                assert exc.value.status_code == expected
            with pytest.raises(HTTPException) as exc:
                backend.translation_scan_route(1, "s", None, {"id": 1}, lambda _: True,
                                               lambda *_: {"url": "outside"}, cleaner, HTTPException)
            assert exc.value.detail == {"code": "cleaner_ocr", "message": "closed"}


def test_scan_slot_distinguishes_own_request_queued_work_and_release():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE scans(user_id, state)")
        db.execute("INSERT INTO scans VALUES (1, 'queued')")
        for backend in (core, reference):
            waiting = ({1: Record(done=lambda: False)}, [])
            assert backend.scan_slot(db, 1, ["queued"], ({}, {}), None, waiting)
            assert not backend.scan_slot(db, 1, ["queued"], ({}, {"a": 1}), None, waiting)
            assert backend.scan_slot(db, 2, ["queued"], ({"a": 2}, {}), None, None)
            assert not backend.scan_slot(db, 2, ["queued"], ({"a": 2}, {}), "a", None)


def test_translation_enqueue_checks_capacity_before_creating_scan():
    for backend in (core, reference):
        events = []

        def check(uid, lane):
            events.append((uid, lane))
            raise HTTPException(409)

        with pytest.raises(HTTPException):
            backend.translation_enqueue_file(4, (None, None, None), ("file", "a.pdf", "m"), ("ru", "en"),
                                             (None, [{}], None), ("source", "model"), (check, None, None))
        assert events == [(4, "file")]


def test_speech_mcp_preserves_selection_and_checks_after_resolving_voice():
    for backend in (core, reference):
        events = []
        body = Record(text="text", voice="raw", language="ru")
        source = {"arguments": {"model": " model "}, "tool": "tts"}
        choice = Record(voice_id="v"), source, 80
        services = (lambda uid, voice: events.append(voice) or {"name": "sample"},
                    lambda uid: events.append(uid), lambda uid, chat: events.append(chat))
        result = backend.speech_from_mcp(7, body, "c", None, choice, services, lambda raw, limit: raw[:limit])
        assert result == ("text", None, " model ", "v", "sample", "ru", source, 80)
        assert events == ["v", 7, "c"]


def test_audio_draft_is_bound_to_owner_expiry_and_reference():
    for backend in (core, reference):
        for uid, now, referenced, expected in ((1, 4, False, ("id", 1.5)), (1, 5, False, None),
                                               (2, 3, False, None), (1, 3, True, None)):
            draft = backend.voice_saved_draft(uid, "opaque", lambda _: '["voice-draft", 1, "id", 1.5, 4]',
                                              RuntimeError, lambda: now, lambda *_: True, lambda *_: referenced)
            assert draft == expected


def test_disk_validation_occurs_after_remote_check_before_commit():
    for backend in (core, reference):
        events = []

        def changed():
            raise HTTPException(409)

        request = Record(method="GET", state=Record(user=Record(id=1), digest="test"))
        before = {"id": 4, "secret_enc": b"old"}

        def live(_, uid, sections):
            events.append((uid, sections))
            return True

        with pytest.raises(HTTPException):
            backend.disk_validate_connection(request, before, lambda _: events.append("check"), live,
                                             lambda _: 1, lambda *_: {"id": 4, "secret_enc": b"new"}, changed)
        assert events == ["check", (1, {"media"})]
        with pytest.raises(HTTPException):
            backend.disk_account_finish(None, 1, request, None, None, False, (None, lambda _: None, lambda _: 1),
                                        (lambda _: [before], changed), (None, None, None), HTTPException)


def test_dav_rejects_doctype_wrong_root_and_invalid_path():
    class Strict(ElementTree.TreeBuilder):
        def doctype(self, *_):
            raise ValueError("doctype")

    good = b'<multistatus xmlns="DAV:"/>'
    for backend in (core, reference):
        assert backend.disk_multistatus(good, ElementTree, Strict, HTTPException).tag == "{DAV:}multistatus"
        for raw in (b"<!DOCTYPE multistatus>" + good, b"<wrong/>", b"<"):
            with pytest.raises(HTTPException) as exc:
                backend.disk_multistatus(raw, ElementTree, Strict, HTTPException)
            assert exc.value.status_code == 502
        for bad in ("\ud800", "..", "a/b"):
            with pytest.raises(HTTPException) as exc:
                backend.disk_path(("parent",), bad, False, 1200, HTTPException)
            assert exc.value.status_code == 422


def test_memory_image_decoding_and_limits():
    def png(color):
        data = BytesIO()
        Image.new("RGB", (4, 3), color).save(data, "PNG")
        return data.getvalue()

    original, edited, mask = png("blue"), png("green"), png("white")
    for backend in (core, reference):
        assert backend.photo_upload(original, 11, False, 12, ImageOps.exif_transpose) is None
        image = backend.photo_upload(original, 12, False, 12, ImageOps.exif_transpose)
        assert image == original
        selection = backend.photo_upload_mask(mask, image, lambda _: (4, 3), ValueError)
        assert backend.photo_merge_mask(image, edited, selection) == edited
        assert backend.photo_result_mime(image, {"PNG": "image/png"}, 12, len(image), RuntimeError, "?") == "image/png"
        with pytest.raises(RuntimeError) as exc:
            backend.photo_result_mime(image, {"PNG": "image/png"}, 11, len(image), RuntimeError, "?")
        assert exc.value.args[0] == "too_big"
        assert backend.scan_photo_header(image, ("PNG",), 12, RuntimeError, "format", "size") == "PNG"
        assert backend.scan_png_blank(image, 1.0)
        assert backend.scan_png_glyphs(image) == 0
        assert backend.scan_png_deskew(image, 40) == image


def test_document_member_budget_and_reader_dispatch():
    xml = b'<w:document xmlns:w="urn:test"><w:p><w:r><w:t>abc</w:t></w:r></w:p></w:document>'
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("word/document.xml", xml)
    for backend in (core, reference):
        assert backend.document_docx(data.getvalue(), len(xml), "{urn:test}", ValueError, "broken") == "abc"
        with pytest.raises(ValueError, match="broken"):
            backend.document_docx(data.getvalue(), len(xml) - 1, "{urn:test}", ValueError, "broken")
        text = backend.document_extract("A.TXT", b"abc", (".txt",), (None, None, None, bytes.decode),
                                        4, ValueError, ("format", "broken", "scan", "long"))
        assert text == "abc"


def test_office_preview_respects_byte_limit_and_checked_opener(tmp_path):
    for i, backend in enumerate((core, reference)):
        base = tmp_path / str(i)
        path, profile = backend.office_preview_stage(base, b"%PDF-1.6", ".pdf", "<profile/>")
        assert (profile / "user" / "registrymodifications.xcu").read_text() == "<profile/>"
        with pytest.raises(RuntimeError):
            backend.office_preview_result(base, ".pdf", backend.spool_open, 7, RuntimeError)
        assert backend.office_preview_result(base, ".pdf", backend.spool_open, 8, RuntimeError) == path.read_bytes()


def test_file_service_rejects_external_endpoint_before_send():
    for backend in (core, reference):
        with pytest.raises(HTTPException) as exc:
            backend.sample_checked_service("speech", {"STUDIO_SAMPLE_TTS_URL": "https://example.test"},
                                           lambda _: True, HTTPException, ValueError)
        assert exc.value.status_code == 403


def test_audio_copy_enforces_actual_bytes_before_publishing(tmp_path):
    source, target = tmp_path / "source", tmp_path / "out"
    source.write_bytes(b"sample")
    for backend in (core, reference):
        assert backend.audio_source_copy(source, target, 5) is None
        assert target.read_bytes() == b""
        assert backend.audio_source_copy(source, target, 6) == 0
        assert target.read_bytes() == b"sample"
        with pytest.raises(RuntimeError):
            backend.audio_worker_result(source, target, backend.spool_open, 4, RuntimeError)
        assert target.read_bytes() == b""


def test_upload_cancellation_between_stream_and_replace_keeps_previous_input(tmp_path):
    target, temp, cancel = (tmp_path / name for name in ("target", ".upload", "cancel"))
    target.write_bytes(b"original")
    for backend in (core, reference):
        staged, records = {tmp_path}, []
        budget = backend.TransferBudget(7, 3)
        backend.media_upload_chunk(budget, b"new", tmp_path, temp, lambda _: Record(free=6), HTTPException)
        temp.write_bytes(b"new")
        cancel.touch()
        with pytest.raises(HTTPException) as exc:
            backend.media_finish_upload(tmp_path, temp, target, None, HTTPException)
        assert exc.value.status_code == 409
        backend.media_close_upload(tmp_path, temp, staged, lambda path, row: records.append((path, row)))
        assert records == [(tmp_path / "status.json", {"state": "cancelled"})]
        assert not temp.exists() and not staged and target.read_bytes() == b"original"
        cancel.unlink()


def test_worker_poll_reports_cancellation_after_progress_snapshot(tmp_path):
    for backend in (core, reference):
        events = []
        tracker = Record(merging=lambda i, n: events.append((i, n)))
        job = Record(path=tmp_path, last_save=1.0, tracker=tracker, save=lambda: events.append("save"))
        reader = Record(done=lambda: False)
        schedule = backend.WorkerSchedule(0, 60)
        assert backend.worker_step(job, reader, 2, 4, lambda: 1.5, schedule) == ("", True)
        (tmp_path / "cancel").touch()
        assert backend.worker_step(job, reader, 2, 4, lambda: 1.6, schedule) == ("cancelled", False)
        assert events == [(2, 4), "save", (2, 4)]
        (tmp_path / "cancel").unlink()
