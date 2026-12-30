"""Отмена во время сохранения, поток воркера и порядок выдачи частей озвучки."""
from io import BytesIO
from types import SimpleNamespace as Record
from urllib.parse import urlsplit
import zipfile

from fastapi import HTTPException
import pytest

import images
import my_files
import speeches
from studio_native import core


def test_personal_preview_uses_full_document_and_retains_session():
    request = Record(headers={"range": "bytes=2-5"}, state=object())
    kind, name, headers, context, full = core.personal_preview_source(
        "notes/отчёт.pdf", request, my_files.preview_kind, Record)
    assert (kind, name, full) == ("pdf", "отчёт.pdf", True)
    assert headers == {"X-Studio-Path": my_files._b64("notes/отчёт.pdf")}
    assert context.state is request.state and not context.headers
    _, _, _, context, full = core.personal_preview_source("a.mp4", request, my_files.preview_kind, Record)
    assert not full and context is request
    assert core.personal_preview_source("a.unknown", request, my_files.preview_kind, Record) is None


def test_personal_preview_checks_page_before_render():
    seen = []
    render = Record(pdf_page_count=lambda _: 3, render_page=lambda _, page: seen.append(page) or b"image",
                    ScanError=ValueError)
    errors = my_files._not_found, my_files.mcp.refused
    with pytest.raises(HTTPException) as exc:
        core.personal_preview_page(b"pdf", 4, render, errors)
    assert exc.value.status_code == 404 and not seen
    body, headers = core.personal_preview_page(b"pdf", 3, render, errors)
    assert seen == [2] and body == b"image"
    assert headers == {"X-Studio-Pages": "3", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def test_socks_proxy_rejects_bad_credentials_before_connect_and_counts_domain_bytes():
    proxy = urlsplit("socks5://example:test@example.test")
    exchange = core.BrokerSocks(proxy, "192.0.2.1", 443)
    assert exchange.advance(b"") == (b"\x05\x01\x02", 2)
    assert exchange.advance(b"\x05\x02") == (b"\x01\x07example\x04test", 2)
    with pytest.raises(ValueError, match="SOCKS5 credentials"):
        exchange.advance(b"\x01\x01")

    exchange = core.BrokerSocks(urlsplit("socks5://example.test"), "192.0.2.1", 443)
    assert exchange.advance(b"") == (b"\x05\x01\x00", 2)
    assert exchange.advance(b"\x05\x00") == (b"\x05\x01\x00\x01\xc0\x00\x02\x01\x01\xbb", 4)
    assert exchange.advance(b"\x05\x00\x00\x03") == (None, 1)
    assert exchange.advance(b"\x04") == (None, 6)
    assert exchange.advance(b"host\x01\xbb") is None


def test_disk_folders_are_checked_just_before_their_header_and_share_file_budget():
    writer = core.DiskZip(3)
    entries = [(("root", "dir"), True), (("root", "dir", "a.txt"), False), (("root", "empty"), True)]
    checked = []

    def next_item():
        return writer.next_entry(entries, "request", "account",
                                 lambda *pair: checked.append(pair), lambda: 1600000000.)

    def reject(*args):
        raise ValueError(*args)

    parts, first = next_item()
    assert parts == ("root", "dir") and checked == [("request", "account")]
    assert next_item() == (("root", "dir", "a.txt"), None)
    block = writer.push(b"abc", pytest.fail)
    with pytest.raises(ValueError) as error:
        writer.push(b"x", reject)
    assert error.value.args[:2] == (413, "yandex_disk_size")
    assert len(checked) == 1
    end = writer.finish()
    _, folder = next_item()
    assert next_item() is None and len(checked) == 2
    with zipfile.ZipFile(BytesIO(first + block + end + folder + writer.close())) as files:
        assert files.namelist() == ["dir/", "dir/a.txt", "empty/"]
        assert files.read("dir/a.txt") == b"abc"


def test_photo_cancelled_during_write_detaches_media_before_cleanup():
    job = Record(id="picture", kind="edit", state="working", seed=9, media_id=None, description=None)
    outcome = core.PhotoOutcome(job)
    assert outcome.picture(job, (b"png", 0, "image/png")) == (b"png", "image/png", 0)
    job.state, job.media_id = "cancelling", "temporary"
    assert outcome.finish(job, None) == (True, "temporary")
    assert job.media_id is None and job.state == "cancelling" and job.seed == 9


def test_photo_release_does_not_replace_error_or_log_unexpected_details(caplog):
    job = Record(id="photo", kind="description", state="working", description_started=True)
    outcome = core.PhotoOutcome(job)
    assert outcome.release(job) == (False, images.DONE_RELEASE_SEC)
    outcome.failure(job, ValueError("private message"), False)
    assert outcome.release(job) == (False, images.CANCEL_RELEASE_SEC)
    assert outcome.finish(job, "released") == (False, None)
    assert (job.state, job.detail) == ("error", "сбой службы: ValueError")
    assert "private message" not in caplog.text


def test_playback_close_blocks_late_reads_even_before_first_open(tmp_path):
    path = tmp_path / "voice.mp3"
    held = core.RecordingPlayback(path)
    held.close()
    assert held.read() == b""
    path.write_bytes(b"a" * (1 << 20) + b"last")
    held = core.RecordingPlayback(path)
    assert held.read() == b"a" * (1 << 20)
    assert held.read() == b"last"
    assert held.read() == b""
    held.close()
    path.unlink()
    assert held.read() == b""


def test_worker_split_utf8_keeps_masking_and_final_incomplete_line():
    output, pipe = BytesIO(), core.WorkerPipe()
    tracker = Record(accept=lambda line, *_: line == "progress")
    job = Record(path="control", data="data", status={}, tracker=tracker, last_save=1., log_bytes=0,
                 secrets=["private"])
    for chunk in (b"control/\xd0", b"\xb0 pri", b"vate\r\nprogress\nHTTP Error 403", b"", b""):
        pipe.consume(chunk, job, output, (0, 1), None, lambda: 1.)
    assert output.getvalue().decode() == "а ***\nHTTP Error 403\n"
    assert job.download_error == "blocked" and job.log_bytes == len(output.getvalue())


def test_disk_check_tolerates_a_moved_file_but_reports_volume_failures(tmp_path):
    def missing(*_):
        raise FileNotFoundError()

    fields = tmp_path, tmp_path, None, 9
    spool = Record(usage=missing, WORK_RESERVE=10, DISK_FLOOR=4)
    assert core.worker_inspect_disk(fields, spool, 4, None, missing) == ("", None)
    spool.usage = lambda *_: (1, 2)
    with pytest.raises(FileNotFoundError):
        core.worker_inspect_disk(fields, spool, 4, None, missing)
    assert core.worker_inspect_disk(fields, spool, 4, None, lambda _: Record(free=2)) == ("space", 2)


def test_disk_check_can_finish_while_tracker_resets_merge_progress(tmp_path):
    results = []
    spool = Record(usage=lambda *_: (1, 2), WORK_RESERVE=10, DISK_FLOOR=4)

    def reset():
        # Во время сброса WorkerTracker уже занят изменением текущей дорожки.
        results.append(core.worker_inspect_disk(fields, spool, 4, None, lambda _: Record(free=2)))

    tracker = core.WorkerTracker({}, reset, None)
    fields = tmp_path, tmp_path, tracker.track, 9
    tracker.accept('studio:begin 80 140 "First"', 0, 1)
    assert results == [("space", 2)]


def test_mcp_speech_parts_use_text_limit_and_wait_for_successful_write(monkeypatch):
    labels = []
    monkeypatch.setattr(speeches.clock, "NOW", lambda: 12.)
    monkeypatch.setattr(speeches, "_store", lambda job: labels.append(job.stage))
    job = Record(text="one two three", mcp_source={"voice_id": "v"}, conn=None, ready=0, files=[])
    tool = {"schema": {"properties": {"text": {"maxLength": 7}}}}
    plan = core.SpeechParts(job, tool)
    assert not plan.local and plan.next_piece(job) == ("one two", "озвучиваю 1 из 2", 1)
    job.files.append("one.wav")
    assert core.speech_current_part(job, 0) is None
    job.ready = 1
    assert plan.next_piece(job) == ("three", "озвучиваю 2 из 2", 2)
    assert core.speech_current_part(job, 0) == "one.wav"
    job.files.append("two.wav")
    assert plan.next_piece(job) is None
    assert labels == ["озвучиваю 1 из 2", "озвучиваю 2 из 2"] and job.stage_at == 12.
    assert core.speech_join_parts(job, lambda ext: "out" + ext) == (["one.wav", "two.wav"], "out.mp3")
    assert job.files[-1] == "out.mp3"
