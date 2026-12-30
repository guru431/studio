"""Отмена, повторные проверки прав и завершение операций медиа и документов."""
import asyncio
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

import audio
import media
import mcp_sections
import ocr
import office_preview
import speech
import speeches
from studio_native import core, execute, stream
import transcripts
import videos


def test_range_checks_after_read_and_closes_on_consumer_exit():
    events = []

    def source():
        try:
            for block in (b"first", b"second", b"third"):
                events.append(block)
                yield block
        finally:
            events.append("closed")

    async def consume():
        blocks = media.checked_chunks(source(), lambda: True)
        assert await anext(blocks) == b"first"
        assert events == [b"first"]
        await blocks.aclose()
        assert events == [b"first", "closed"]
        events.clear()
        blocks = media.checked_chunks(source(), lambda: len(events) == 1)
        assert [data async for data in blocks] == [b"first"]

    asyncio.run(consume())
    assert events == [b"first", b"second", "closed"]


def test_archive_rechecks_all_sources_before_central_directory(monkeypatch):
    seen = []
    closed = []

    def chunks():
        try:
            yield "source", b"content"
            yield None, b"directory"
        finally:
            closed.append(True)

    async def iterate(items):
        for item in items:
            yield item

    def protected(uid, ids):
        seen.append((uid, list(ids)))
        return "second" in ids

    monkeypatch.setattr(media.lock_policy, "stream_live", lambda digest, uid: (digest, uid) == ("session", 7))
    monkeypatch.setattr(media.protected_policy, "any_protected_media", protected)
    request = SimpleNamespace(state=SimpleNamespace(digest="session"))
    selection = ({"source": ["first"]}, ["first", "second"])

    async def consume():
        blocks = stream(core.media_archive_chunks(chunks(), iterate, request, 7, selection))
        assert await anext(blocks) == b"content"
        with pytest.raises(media.StorageError):
            await anext(blocks)

    asyncio.run(consume())
    assert seen == [(7, ["first"]), (7, ["first", "second"])]
    assert closed == [True]


def test_video_stream_stops_at_limit_without_read_ahead():
    sent = []

    async def source():
        for block in (b"abc", b"d", b"last"):
            sent.append(block)
            yield block

    async def consume():
        active = {}
        with core.VideoTransfer("job", {}, active, 3) as transfer:
            blocks = videos._limited(source(), transfer)
            assert await anext(blocks) == b"abc"
            assert sent == [b"abc"]
            with pytest.raises(videos.TooBig):
                await anext(blocks)
        assert not active

    asyncio.run(consume())
    assert sent == [b"abc", b"d"]


def test_replaced_ocr_lease_survives_old_release(monkeypatch):
    old, new = object(), object()
    leases = {"gateway": old}

    async def release(conn, busy):
        assert conn is old and not busy()
        leases["gateway"] = new
        return True

    monkeypatch.setattr(ocr, "LEASED", leases)
    monkeypatch.setattr(ocr, "_scanning", lambda: False)
    monkeypatch.setattr(ocr, "release", release)
    asyncio.run(execute(core.scan_release_idle()))
    assert leases == {"gateway": new}


def test_file_writer_failure_during_publication_discards_path(monkeypatch):
    events = []
    writing = set()
    monkeypatch.setattr(media, "SAVING", writing)
    monkeypatch.setattr(media, "WRITERS", set())
    monkeypatch.setattr(media, "_plan", lambda *_: ("id", "relative"))
    monkeypatch.setattr(media, "queue", lambda uid, rows: events.append(("queued", uid, rows)))

    def write(uid, data, mime, name, *, thumb, plan):
        assert plan == ("id", "relative") and writing == {"id"}
        return media.Written("id", uid, "relative", mime, len(data), thumb, name)

    def reject(*args):
        assert not writing
        raise HTTPException(409, "history changed")

    async def purge(rows):
        events.append(("purged", rows))

    monkeypatch.setattr(media, "write", write)
    monkeypatch.setattr(media, "_insert", reject)
    monkeypatch.setattr(media, "_purge", purge)
    with pytest.raises(HTTPException) as raised:
        asyncio.run(media.save_async(7, b"sample", "audio/wav", "clip.wav"))
    assert raised.value.status_code == 409
    assert events == [("queued", 7, [("id", "relative")]), ("purged", [("id", "relative")])]


def test_office_worker_rejects_oversize_header_before_reading_result(monkeypatch):
    sent = []

    async def connect(socket):
        assert socket == "worker"

        async def drain():
            sent.append("drained")

        async def readexactly(size):
            assert size == office_preview.SIZE_BYTES
            return (office_preview.LIMIT + 1).to_bytes(size, "big")

        return (SimpleNamespace(readexactly=readexactly),
                SimpleNamespace(write=sent.append, drain=drain, close=lambda: sent.append("closed")))

    monkeypatch.setattr(asyncio, "open_unix_connection", connect, raising=False)
    with pytest.raises(office_preview.PreviewError):
        asyncio.run(execute(core.office_send_worker("worker", b"header", b"document")))
    assert sent == [b"header", b"document", "drained", "closed"]


def test_audio_worker_disconnect_wins_even_when_result_is_ready(tmp_path):
    folder = tmp_path / "request"
    folder.mkdir()
    (folder / "result.wav").write_bytes(b"partial")

    async def scenario():
        loop = asyncio.get_running_loop()
        work, disconnected = loop.create_future(), loop.create_future()
        work.set_result(b"ok")
        disconnected.set_result(b"")
        assert await execute(core.audio_receive_worker(work, disconnected, folder)) is None

    asyncio.run(scenario())
    assert not folder.exists()


def test_office_disconnect_cancels_render_and_waits_for_cleanup(monkeypatch):
    events = []

    async def render(data, suffix, binary, target):
        assert (data, suffix, binary, target) == (b"example", ".docx", "converter", ".pdf")
        events.append("started")
        try:
            await asyncio.Event().wait()
        finally:
            events.append("closed")

    async def scenario():
        reader = asyncio.StreamReader()
        header = core.office_request(".docx", ".pdf", 7, office_preview.PAIRS, office_preview.LIMIT)
        reader.feed_data(header + b"example")
        reader.feed_eof()
        assert await execute(core.office_receive_worker(reader, "converter")) is None

    monkeypatch.setattr(office_preview, "render", render)
    asyncio.run(scenario())
    assert events == ["started", "closed"]


@pytest.mark.parametrize("by_user", [True, False])
def test_speech_cancellation_finishes_only_after_temporary_files(monkeypatch, by_user):
    events = []
    job = speeches.Job("speech", 9, None, "model", "voice", "private", files=["piece"], by_user=by_user)

    async def cancel(current):
        assert current is job
        raise asyncio.CancelledError

    async def cleanup(*files):
        assert job.text == "" and speeches.JOBS[job.id] is job
        events.append(("removed", files))
        raise asyncio.CancelledError

    def finish(ident, status, detail, **extra):
        events.append((ident, status))

    monkeypatch.setattr(speeches, "JOBS", {job.id: job})
    monkeypatch.setattr(speeches, "_synthesize", cancel)
    monkeypatch.setattr(speeches, "_finish", finish)
    monkeypatch.setattr(audio, "remove_temp", cleanup)
    if by_user:
        asyncio.run(speeches.run(job))
    else:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(speeches.run(job))
    assert events == [("removed", ("piece",)), ("speech", "cancelled" if by_user else "error")]
    assert not speeches.JOBS


def test_transcription_tool_keeps_downloaded_files_when_cancelled(monkeypatch):
    job = SimpleNamespace(user_id=8, language="ru", mcp_source={"arguments": {}}, files=[])
    session = object()
    tool = {"limits": {"max_seconds": 200}}
    listed = [tool]

    async def read(path):
        return b"mp3"

    async def send(*args):
        assert args == (8, "transcribe", job.mcp_source, session, tool, listed, b"mp3",
                        "audio/mpeg", "audio.mp3", {"language": "ru"})
        return "reply"

    async def segments(current, result):
        assert current is session and result == "reply"
        return []

    async def attachments(current, result):
        yield "first"
        raise asyncio.CancelledError

    monkeypatch.setattr(transcripts, "_store", lambda *args: None)
    monkeypatch.setattr(speech, "read_recording", read)
    monkeypatch.setattr(mcp_sections, "asr_model_options", lambda *args: {"max_seconds": 75})
    monkeypatch.setattr(mcp_sections, "run_media", send)
    monkeypatch.setattr(mcp_sections, "transcript_segments", segments)
    monkeypatch.setattr(mcp_sections, "transcript_files", attachments)
    step, recognize = core.recording_tool_session(job, (session, tool, listed))
    assert step == 75
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(recognize("sample"))
    assert job.files == ["first"]


def test_broker_length_leaves_the_following_message_unread():
    async def scenario():
        reader = asyncio.StreamReader()
        reader.feed_data(b"x" * 65537 + b"next")
        reader.feed_eof()
        sizes = []

        async def drain():
            sizes.append("drained")

        writer = SimpleNamespace(write=lambda block: sizes.append(len(block)), drain=drain)
        await execute(core.broker_transfer(reader, writer, 65537))
        assert sizes == [65536, "drained", 1, "drained"]
        assert await reader.read() == b"next"

    asyncio.run(scenario())


def test_broker_finishes_early_response_before_cancelling_upload():
    async def scenario():
        loop = asyncio.get_running_loop()
        upload, download = loop.create_future(), loop.create_future()
        download.set_result(None)
        await execute(core.broker_exchange(upload, download))
        assert upload.cancelled()

    asyncio.run(scenario())


def test_translation_stops_consuming_after_subscriber_cancels():
    markers = []

    async def lines():
        yield 'data: {"choices":[{"delta":{"content":"first"}}]}'
        markers.append("extra")
        yield "data: [DONE]"

    def cancel(piece):
        markers.append(piece)
        raise asyncio.CancelledError

    reply = SimpleNamespace(status_code=200, aiter_lines=lines)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(execute(core.translation_read_lines(reply, object(), False, cancel)))
    assert markers == ["first"]


def test_audio_concat_removes_its_list_when_runner_is_cancelled(tmp_path):
    output = tmp_path / "combined.mp3"
    listing = output.with_suffix(".txt")

    async def runner(args):
        assert str(listing) in args and listing.exists()
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(audio.transcode("concat", [tmp_path / "one.mp3"], output, runner=runner))
    assert not listing.exists()
