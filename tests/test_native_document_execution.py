"""Контракты отмены раннера, передачи порций перевода и чтения разворотов."""
import asyncio
from contextlib import closing
from io import BytesIO
from pathlib import Path
import sqlite3
import subprocess
import threading
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image
from pypdf import PdfWriter

import document_worker
import documents
import ocr
import ocr_render
import office_preview
import translate
import translate_text
from studio_native import core


def test_scan_job_is_visible_only_after_commit_including_handwriting(monkeypatch):
    monkeypatch.setattr(ocr, "JOBS", {})
    monkeypatch.setattr(ocr, "_check_queue", lambda uid: None)
    monkeypatch.setattr(ocr.operations, "check", lambda uid: None)
    monkeypatch.setattr(ocr.operations, "capture", lambda uid: (uid, 3))
    monkeypatch.setattr(ocr.clock, "NOW", lambda: 15.0)
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE owners(id PRIMARY KEY);
            CREATE TABLE scans(id PRIMARY KEY, user_id, connection_id, model, name, source_media_id,
                origin, attachment_id, pages, done_pages, state, detail, created, mcp_source, handwriting,
                FOREIGN KEY(user_id) REFERENCES owners(id) DEFERRABLE INITIALLY DEFERRED);
            CREATE TABLE scan_pages(scan_id, user_id, n, media_id, state, text);
        """)
        args = (db, 7, (None, "model", {"source": 1}), ("note", None, "section", None),
                [{"n": 1, "state": "waiting", "media_id": "page"}], True)
        with pytest.raises(sqlite3.IntegrityError):
            ocr.Job.submit(*args)
        assert not db.in_transaction and not ocr.JOBS
        assert db.execute("SELECT id FROM scans").fetchall() == []
        assert db.execute("SELECT n FROM scan_pages").fetchall() == []
        db.execute("INSERT INTO owners VALUES(7)")
        sid = ocr.Job.submit(*args)
        assert ocr.JOBS[sid].epoch == (7, 3) and ocr.JOBS[sid].stage_at == 15
        assert db.execute("SELECT id, handwriting FROM scans").fetchall() == [(sid, 1)]


def test_handwriting_augments_only_primary_noncompact_requests():
    def payload(prompt, compact=False):
        return core.scan_payload("model", b"page", prompt, "primary", lambda _: "custom", 200,
                                 compact, "handwritten")

    assert payload("primary")["messages"][1]["content"][1]["text"] == "custom\nhandwritten"
    assert payload("retry")["messages"][1]["content"][1]["text"] == "retry"
    assert set(payload("primary", True)) == {"image", "model"}


def test_office_empty_djvu_is_one_form_feed_but_empty_pdf_is_invalid(tmp_path):
    settings = office_preview.BOOKS, office_preview.OCR_LANGS, office_preview.PROFILE, "path"
    target, empty, steps, env = core.office_preview_plan(
        tmp_path, b"source", ".djvu", ".txt", "office",
        ("python", "sandbox", office_preview.LIMIT, office_preview.RESTART), settings)
    assert target == ".txt" and empty == "source.txt"
    assert "/usr/bin/djvutxt" in steps.current()
    assert env["HOME"] == str(tmp_path)
    (tmp_path / empty).write_bytes(b"")
    (tmp_path / "source.pdf").write_bytes(b"")
    assert core.office_preview_result(tmp_path, target, None, 128, ValueError, empty) == b"\f"
    with pytest.raises(ValueError):
        core.office_preview_result(tmp_path, ".pdf", lambda path: path.open("rb"), 128, ValueError)


def test_job_buffers_keep_finished_text_and_stop_at_cancellation():
    conn = SimpleNamespace(kind="srvllm", base_url="https://example.test")
    job = translate.Job("t", 7, conn, "model")
    assert job.stage == translate.QUEUED and job.glossary == () and job.request is None
    job.output.set("Первая. ")
    job.output.begin(False)
    job.on_delta("Вто")
    assert job.live == "Первая. Вто"
    job.on_text("Вторая.")
    assert job.live == "Первая. Вторая."
    job.cancel = True
    with pytest.raises(translate._Cancelled):
        job.on_delta("!")
    assert job.live == "Первая. Вторая."
    assert translate.Job("other", 7, conn, "model").live == ""
    assert not job.release_needed(lambda *_: False)
    assert job.release_needed(lambda *_: True)
    assert not job.release_needed(lambda *_: True)

    scan = ocr.Job("s", 7, conn, epoch=(1, 2))
    leases = {}
    assert scan.first_request() and not scan.first_request()
    scan.lease(leases)
    assert scan.epoch == (1, 2) and leases == {conn.base_url: conn}
    scan.cancel = True
    leases.clear()
    with pytest.raises(ocr._Cancelled):
        scan.lease(leases)
    assert leases == {}


def test_job_cancellation_propagates_only_for_the_runner(monkeypatch):
    results = []
    job = translate.Job("t", 7, None, "model")
    replacement = translate.Job("t", 7, None, "other")
    monkeypatch.setattr(translate, "_finish", lambda *args: results.append(args))
    monkeypatch.setattr(translate, "JOBS", {"t": job})
    with core.DocumentExecution(job, False):
        translate.JOBS["t"] = replacement
        raise translate._Cancelled()
    assert results == [("t", "cancelled", translate.CANCELLED)]
    assert translate.JOBS.get("t") is replacement
    with pytest.raises(asyncio.CancelledError), core.DocumentExecution(replacement, False):
        raise asyncio.CancelledError()
    assert results[-1] == ("t", "error", translate.INTERRUPTED)
    assert not translate.JOBS

    scan = ocr.Job("s", 7, None, stopped=True)
    monkeypatch.setattr(ocr, "_finish", lambda *args: results.append(args))
    monkeypatch.setattr(ocr, "JOBS", {"s": scan})
    with pytest.raises(asyncio.CancelledError), core.DocumentExecution(scan, True):
        raise asyncio.CancelledError()
    assert results[-1] == ("s", "cancelled", ocr.CANCELLED, None)
    assert not ocr.JOBS


def test_private_transport_details_do_not_reach_the_job():
    err = httpx.ReadTimeout("private input")
    failure = core.document_transport_error(err, None, True, False)
    assert isinstance(failure, ocr.OcrError)
    assert str(failure) == "распознавание не ответило вовремя"
    failure = core.document_transport_error(err, None, False, False)
    assert isinstance(failure, translate_text.TranslateError)
    assert str(failure) == f"шлюз не ответил за {translate_text.READ_SEC} с"


def test_lease_policy_distinguishes_busy_temporary_and_permanent_refusal(caplog):
    conn = SimpleNamespace(kind="srvllm")
    release = core.ScanRelease(conn, 1)
    assert release.pending(lambda: True)
    assert release.retry(SimpleNamespace(status_code=409), PermissionError, ocr.log)
    assert not release.pending(lambda: True) and not release.settled
    for reason, settled in [(PermissionError("private"), True), (httpx.ReadTimeout("private"), False)]:
        release = core.ScanRelease(conn, 3)
        assert not release.retry(reason, PermissionError, ocr.log)
        assert release.settled is settled
    assert "private" not in caplog.text


def test_translation_rechecks_protection_on_each_ocr_request():
    flags = iter([False, True])
    checks = []
    cleaner = SimpleNamespace(dialog_routed=lambda *_: next(flags),
                              refuse_ocr=lambda reader, private: checks.append((reader, private)))
    job = translate.Job("t", 7, SimpleNamespace(id=1, routed=False), "model", ocr_conn="reader")
    job.check_reader(cleaner)
    job.check_reader(cleaner)
    assert checks == [("reader", False), ("reader", True)]


def test_document_child_timeout_hides_input_and_releases_capacity(monkeypatch):
    slots, work = threading.BoundedSemaphore(1), []
    monkeypatch.setattr(document_worker, "SLOTS", slots)
    monkeypatch.setenv("STUDIO_PRIVATE_TEST", "marker")

    def timeout(argv, **kwargs):
        assert len(argv) == 2 and Path(argv[1]).name == "document_worker.py"
        assert "STUDIO_PRIVATE_TEST" not in kwargs["env"]
        assert kwargs["env"]["STUDIO_DOCUMENT_CHILD"] == "1"
        assert kwargs["stderr"] == subprocess.DEVNULL and kwargs["input"].endswith(b"private")
        work.append(Path(kwargs["cwd"]))
        assert work[-1].is_dir()
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    with slots, pytest.raises(documents.DocumentError) as busy:
        document_worker.run("text", [("a.txt", b"private")])
    assert busy.value.status == 429 and not work
    with pytest.raises(documents.DocumentError) as failed:
        document_worker.run("text", [("a.txt", b"private")])
    assert str(failed.value) == documents.BROKEN
    assert not work[-1].exists() and slots.acquire(blocking=False)
    slots.release()


def test_stream_preserves_subscriber_errors_and_rejects_truncation():
    def reject(_):
        raise ValueError("subscriber")

    line = 'data: {"choices":[{"delta":{"content":"готово"},"finish_reason":"length"}]}'
    with pytest.raises(ValueError, match="subscriber"):
        core.TranslationStream().receive(line, reject)
    stream, output = core.TranslationStream(), []
    assert stream.receive(line, output.append)
    assert not stream.receive("data: [DONE]", output.append)
    assert output == ["готово"]
    with pytest.raises(translate_text.Cut):
        stream.complete("source", "")
    with pytest.raises(translate_text.TranslateError, match=translate_text.EMPTY):
        core.translation_checked("   ", "source", "")


def test_translation_tool_respects_fixed_instructions_and_portion_boundaries():
    source = {"arguments": {"instructions": "fixed"}}
    job = translate.Job("t", 7, None, "model", mcp_source=source, tone="formal")
    tool = {"schema": {"properties": {
        "text": {"maxLength": 5}, "instructions": {"type": "string", "const": "fixed"}}}}
    parts, instructions = core.TranslationPieces.for_tool(
        "Hello world", "Private.", tool, source["arguments"], translate_text)
    for piece, reply in [("Hello", "Привет"), ("world", "мир")]:
        values = parts.values(job, "en", "ru", instructions, translate_text.PROMPT_RULES)
        assert values["text"] == piece and values["instructions"] == "fixed"
        parts.accept_tool({"content": [{"type": "text", "text": reply}]}, translate_text)
    assert parts.values(job, "en", "ru", instructions, translate_text.PROMPT_RULES) is None
    assert parts.text == "Привет мир"
    assert source["arguments"] == {"instructions": "fixed"}


def test_spread_preview_renders_once_and_releases_pdfium_on_failure(monkeypatch):
    png = BytesIO()
    sample = Image.new("RGB", (81, 24), "white")
    sample.paste("red", (0, 0, 40, 24))
    sample.save(png, "PNG")
    calls = []

    def render(raw, page):
        calls.append((raw, page))
        return png.getvalue()

    monkeypatch.setattr(ocr_render, "render_page", render)
    plan = {"parts": [("part", [(0, 1)])], "excluded": [], "kept": []}
    view = core.pdf_render_preview("spread", [("file", b"raw")], plan, True, 90)
    right, left = view["parts"][0]["images"]
    assert right != left and calls == [(b"raw", 1)]
    writer = PdfWriter()
    writer.add_blank_page(150, 100)

    def broken(_):
        assert ocr_render.PDFIUM.locked()
        raise ocr_render.ScanError("unreadable")

    monkeypatch.setattr(ocr_render, "_open", broken)
    with pytest.raises(ocr_render.ScanError, match="unreadable"):
        next(core.PdfSpreads(writer.pages, [0], False, lambda _: b"bad"))
    assert not ocr_render.PDFIUM.locked()
