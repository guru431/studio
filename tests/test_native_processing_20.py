"""Контракты приёма файлов и завершения заданий серверного ядра."""
import asyncio
from contextlib import asynccontextmanager
import io
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

import async_file
import audio_worker
import documents
import forms
import images
import mcp_sections
import media
import media_broker
import media_spool
import media_workbench
import media_worker
import ocr
import ocr_render
import office_tools
import pdf_tools
import speeches
import table_analysis
import transcripts
import translate
import translate_text
import videos
import voices


@pytest.mark.parametrize("failure, status", [(FileNotFoundError, 404), (OSError, 503)])
def test_media_history_errors_hide_backend_details(monkeypatch, failure, status):
    calls = []

    def path(uid, ident):
        calls.append((uid, ident))
        return object()

    def read(file, limit):
        raise failure("private location")

    monkeypatch.setattr(media, "path", path)
    monkeypatch.setattr(forms, "_load", read)
    with pytest.raises(HTTPException) as error:
        asyncio.run(forms.photo(8, None, "A" * 32))
    assert error.value.status_code == 404 and not calls
    with pytest.raises(HTTPException) as error:
        asyncio.run(forms.photo(8, None, "b" * 32))
    assert calls == [(8, "b" * 32)]
    assert error.value.status_code == status and "private" not in str(error.value.detail)


def test_photo_choice_stops_after_first_compatible_gateway(monkeypatch):
    first, second = object(), object()

    def gateways(uid):
        assert uid == 12
        yield first
        yield second
        pytest.fail("unnecessary gateway lookup")

    def options(conn, section):
        assert section == "photo"
        return {"source": {"format": "description", "capabilities": ["translate"] if conn is second else []}}

    monkeypatch.setattr(images, "_photo_gateways", gateways)
    monkeypatch.setattr(images.model_options, "for_section", options)
    assert images._photo_operation(12, "description", "translate") == (second, "source")


@pytest.mark.parametrize("section", ["ocr", "translate"])
def test_mcp_session_open_failure_has_section_specific_message(monkeypatch, section):
    job = SimpleNamespace(user_id=8, mcp_source={"tool": "test"})

    @asynccontextmanager
    async def unavailable(uid, area, source):
        assert (uid, area, source) == (8, section, job.mcp_source)
        raise HTTPException(503, {"message": "недоступно"})
        yield

    monkeypatch.setattr(mcp_sections, "media_tool", unavailable)
    if section == "ocr":
        with pytest.raises(ocr.PageFailed, match="недоступно"):
            asyncio.run(ocr._mcp_page(job, b"page"))
    else:
        with pytest.raises(translate_text.TranslateError, match="недоступно"):
            asyncio.run(translate._mcp_chunk(job, "word", "en", "ru", ""))


@pytest.mark.parametrize("module", [speeches, transcripts])
def test_stop_user_shields_final_cleanup_from_disconnect(monkeypatch, module):
    actions = []

    async def run():
        cleaning, done = asyncio.Event(), asyncio.Event()

        async def running():
            try:
                await asyncio.Future()
            finally:
                cleaning.set()
                await done.wait()
                actions.append("clean")

        task = asyncio.create_task(running())
        other = asyncio.create_task(asyncio.sleep(0))
        job = SimpleNamespace(task=task, user_id=10, by_user=False)
        peer = SimpleNamespace(task=other, user_id=11, by_user=False)
        monkeypatch.setattr(module, "JOBS", {"job": job, "other": peer})
        monkeypatch.setattr(module, "_drop_waiting", actions.append)
        await asyncio.sleep(0)
        client = asyncio.create_task(module.stop_user(10))
        await cleaning.wait()
        client.cancel()
        with pytest.raises(asyncio.CancelledError):
            await client
        assert job.by_user and not peer.by_user and not task.done()
        done.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await other

    asyncio.run(run())
    assert actions == [10, "clean"]


def test_audio_worker_cancelled_waiter_never_creates_directory(tmp_path, monkeypatch):
    async def run():
        slots = asyncio.Semaphore(0)
        monkeypatch.setattr(audio_worker, "_slots", slots)
        request = asyncio.create_task(audio_worker.request(tmp_path, "compress", [], None, {}))
        await asyncio.sleep(0)
        assert not request.done()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert not list(tmp_path.iterdir())

    asyncio.run(run())


def test_pdf_request_checks_upload_before_refusing_busy_worker(monkeypatch):
    limits = []

    async def read(request, limit):
        limits.append(limit)
        if len(limits) == 1:
            raise documents.DocumentError("слишком большой файл", 413)
        return []

    async def run():
        lock = asyncio.Lock()
        monkeypatch.setattr(pdf_tools, "WORK", lock)
        async with lock:
            with pytest.raises(HTTPException) as first:
                await pdf_tools.run("merge", None)
            assert first.value.status_code == 413 and first.value.detail["code"] == "upload"
            with pytest.raises(HTTPException) as second:
                await pdf_tools.run("split", None)
            assert second.value.status_code == 409 and second.value.detail["code"] == "busy"
            assert lock.locked()

    monkeypatch.setattr(documents, "read_uploads", read)
    asyncio.run(run())
    assert limits == [pdf_tools.PAGES_MAX, 1]


def test_voice_rename_checks_owner_before_title_or_write(monkeypatch):
    def denied(uid, voice):
        assert (uid, voice) == (7, "foreign")
        raise HTTPException(404)

    monkeypatch.setattr(voices, "_row", denied)
    monkeypatch.setattr(voices, "_title", lambda *_: pytest.fail("unauthorized rename"))
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=7)))
    with pytest.raises(HTTPException) as error:
        asyncio.run(voices.rename_voice("foreign", voices.VoiceIn(name=""), request))
    assert error.value.status_code == 404


def test_archive_releases_reader_and_masks_storage_errors(monkeypatch, caplog):
    reader = io.BytesIO(b"short")
    monkeypatch.setattr(media, "open_summed", lambda _: (reader, 0, 10, None))
    archive = media._zip([("clip", Path("private"), 0)], None)
    with pytest.raises(media.StorageError, match="хранилище оборвало чтение") as caught:
        list(archive)
    assert reader.closed
    assert "private" not in repr(caught.value) and "private" not in caplog.text


def test_sheet_setup_failure_closes_both_books(monkeypatch):
    import openpyxl

    closed = []

    class Book:
        def __init__(self, formulas):
            self.formulas = formulas

        def __getitem__(self, name):
            raise KeyError(name)

        def close(self):
            closed.append(self.formulas)

    monkeypatch.setattr(openpyxl, "load_workbook", lambda _, **kw: Book(not kw.get("data_only")))
    monkeypatch.setattr(office_tools, "workbook_data", lambda data: data)
    with pytest.raises(KeyError):
        list(office_tools.sheet_rows(b"x", "missing", check_formulas=True))
    assert closed == [False, True]


def test_workbench_cookie_save_rechecks_access_before_writing(monkeypatch):
    events = []

    async def read(request, limit):
        assert limit == media_spool.COOKIE_MAX
        events.append("read")
        return b"data"

    def deny(request):
        events.append("recheck")
        raise HTTPException(423)

    monkeypatch.setattr(forms, "read_body", read)
    monkeypatch.setattr(media_workbench.auth, "recheck", deny)
    monkeypatch.setattr(media_workbench.media_proxy, "save_youtube_cookies",
                        lambda *_: pytest.fail("unexpected save"))
    with pytest.raises(HTTPException) as error:
        asyncio.run(media_workbench.save_youtube_cookies(object()))
    assert error.value.status_code == 423 and events == ["read", "recheck"]


def test_proxy_callback_is_awaitable_and_releases_client_on_eof(monkeypatch):
    async def start(accept, host, port):
        assert host == "127.0.0.1" and port == 0
        return SimpleNamespace(accept=accept)

    async def run():
        server = await media_worker.proxy_socket(Path("unused"))
        assert server.service_key and not server.tunnels
        reader = asyncio.StreamReader()
        reader.feed_eof()
        closed = []
        await server.accept(reader, SimpleNamespace(close=lambda: closed.append(True)))
        assert not server.tunnels and closed == [True]

    monkeypatch.setattr(asyncio, "start_server", start)
    asyncio.run(run())


def test_broker_checks_all_resolved_addresses_before_connecting(monkeypatch):
    async def run():
        async def lookup(host, port, *, type):
            assert (host, port, type) == ("media.example.org", 443, media_broker.socket.SOCK_STREAM)
            return [(None, None, None, None, (address, port)) for address in ("one", "one", "two")]

        checked = []
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", lookup)
        monkeypatch.setattr(media_broker, "public_ip", lambda ip: checked.append(ip) or ip == "one")
        with pytest.raises(ValueError, match="address"):
            await media_broker.addresses("media.example.org", 443, public=True)
        assert checked == ["one", "two"]

    asyncio.run(run())


def test_reader_releases_after_cancelled_consumer(tmp_path):
    source = tmp_path / "payload"
    source.write_bytes(b"content")
    opened = []

    async def consume():
        async with async_file.reading(source) as handle:
            opened.append(handle)
            assert not handle.closed
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(consume())
    assert len(opened) == 1 and opened[0].closed


def test_video_download_enters_budget_before_stream_and_unwinds_on_failure(monkeypatch):
    events = []

    @asynccontextmanager
    async def budget(seconds):
        assert seconds == videos.FETCH_SEC
        events.append("timer")
        try:
            yield
        finally:
            events.append("released")

    @asynccontextmanager
    async def stream(conn, method, url, *, timeout):
        assert (method, url, timeout) == ("GET", "url", videos.VIDEO_TIMEOUT_SEC)
        events.append("opened")
        try:
            raise OSError("closed")
            yield
        finally:
            events.append("closed")

    monkeypatch.setattr(videos, "_url", lambda *_: "url")
    monkeypatch.setattr(videos.clock, "TIMEOUT", budget)
    monkeypatch.setattr(videos.upstream, "stream", stream)
    with pytest.raises(OSError, match="closed"):
        asyncio.run(videos._download({"gateway_id": "job"}, None, "file"))
    assert events == ["timer", "opened", "closed", "released"]


def test_pdfium_count_releases_lock_after_open_failure(monkeypatch):
    def broken(data):
        assert ocr_render.PDFIUM.locked()
        raise ocr_render.ScanError("invalid")

    monkeypatch.setattr(ocr_render, "_open", broken)
    with pytest.raises(ocr_render.ScanError, match="invalid"):
        ocr_render.pdf_page_count(b"broken")
    assert not ocr_render.PDFIUM.locked()


def test_table_routing_preserves_json_error_and_explicit_delimiter(monkeypatch):
    monkeypatch.setattr(office_tools, "text_rows", lambda text, delimiter: [text, delimiter])
    with pytest.raises(documents.DocumentError, match="JSON"):
        table_analysis.input_rows("[invalid", "")
    assert table_analysis.input_rows("[invalid", ";") == ["[invalid", ";"]
