"""Границы заданий, туннелей и обработки файлов в серверном ядре."""
import asyncio
from contextlib import asynccontextmanager
import io
import os
from types import SimpleNamespace
from urllib.parse import urlsplit

from fastapi import HTTPException
import pytest

import audio
import audio_worker
import card
import documents
import image_upload
import images
import mcp_sections
import media
import media_broker
import media_sandbox
import media_spool
import media_workbench
import media_worker
import ocr
import office_preview
import pdf_tools
import sample_tools
import speeches
from studio_native import core, execute
import translate
import video_dub
import videos


class Writer:
    def __init__(self):
        self.data = bytearray()
        self.closed = False

    def write(self, data):
        self.data.extend(data)

    async def drain(self):
        pass

    def close(self):
        self.closed = True


def test_broker_service_rejects_mismatched_pin_before_any_transfer(monkeypatch):
    outbound, client = Writer(), Writer()

    async def connect(host, port, *, public, tls):
        assert (host, port, public) == ("asr.example.org", 443, False)
        assert not tls.check_hostname
        return None, outbound

    monkeypatch.setattr(media_broker, "connect", connect)
    monkeypatch.setattr(media_broker, "_peer_key", lambda writer: b"another key")
    request = [b"POST /studio-asr/0/speech/transcriptions HTTP/1.1",
               b"Content-Length: 1", b"Expect: 100-continue", b"", b""]
    services = {"asr": "https://asr.example.org", "asr_key": "test-key", "asr_pin": "sha256//" + "A" * 43 + "="}
    with pytest.raises(ValueError, match="service pin"):
        asyncio.run(media_broker.service_request(request, services, None, client))
    assert outbound.closed and not outbound.data and not client.data


def test_broker_cancellation_closes_admitted_tunnel(monkeypatch):
    async def run():
        reached = asyncio.Event()
        client, remote = Writer(), Writer()
        incoming = asyncio.StreamReader()
        incoming.feed_data(b"P" + b"a" * 32 + b"CONNECT example.org:443 HTTP/1.1\r\n\r\n")
        proxy = media_broker.Proxy("https://proxy.example.org")
        events = []

        def policy(token):
            events.append(token)
            return None, proxy, {}

        async def addresses(host, port, *, public):
            assert (host, port, public) == ("example.org", 443, True)
            return ["203.0.113.1"]

        async def relay(selected, address, port):
            assert (selected, address, port) == (proxy, "203.0.113.1", 443)
            return None, remote

        async def exchange(*_):
            reached.set()
            await asyncio.Future()

        monkeypatch.setattr(media_broker, "addresses", addresses)
        monkeypatch.setattr(media_broker, "via_proxy", relay)
        monkeypatch.setattr(media_broker, "exchange", exchange)
        broker = media_broker.Broker(None, policy)
        task = asyncio.create_task(broker.accept(incoming, client))
        await asyncio.sleep(0)
        if task.done():
            await task
        assert reached.is_set() and task in broker.tunnels and task in broker.clients
        assert client.data == b"HTTP/1.1 200 Connection Established\r\n\r\n"
        broker._cancel_tunnels("a" * 32)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert client.closed and remote.closed and not broker.tunnels and not broker.clients
        assert events == ["a" * 32, "a" * 32]

    asyncio.run(run())


def test_worker_rejects_other_service_key_and_discards_client(tmp_path, monkeypatch):
    async def run():
        reader = asyncio.StreamReader()
        reader.feed_data(b"POST /studio-asr/0/speech/transcriptions HTTP/1.1\r\nAuthorization: Bearer wrong\r\n\r\n")
        clients, writer = set(), Writer()
        monkeypatch.setattr(asyncio, "open_unix_connection", lambda *_: pytest.fail("unexpected connection"), raising=False)
        await execute(core.worker_forward_client(clients, tmp_path / ("b" * 32), "fixture", reader, writer))
        assert not clients and writer.closed and not writer.data

    asyncio.run(run())


def test_relay_closes_before_retrying_tls_and_keeps_hostname(monkeypatch):
    seen = []

    async def addresses(host, port, *, public):
        assert public
        return ["203.0.113.1", "203.0.113.2"]

    async def relay(_proxy, address, port):
        writer = Writer()

        async def handshake(_context, *, server_hostname, ssl_handshake_timeout):
            assert (server_hostname, ssl_handshake_timeout, port) == ("proxy.example.org", 5, 443)
            if address.endswith(".1"):
                raise OSError("no route")

        writer.start_tls = handshake
        if seen:
            assert seen[0].closed
        seen.append(writer)
        return address, writer

    monkeypatch.setattr(media_broker, "addresses", addresses)
    monkeypatch.setattr(media_broker, "via_proxy", relay)
    proxy = media_broker.Proxy("https://proxy.example.org", relay="http://relay.example.org")
    address, writer = asyncio.run(media_broker.connect_proxy(proxy, urlsplit(proxy.url), 443))
    assert address == "203.0.113.2" and writer is seen[1] and not writer.closed


def test_cancelled_process_waits_for_group_and_reader(tmp_path, monkeypatch):
    events = []
    process = SimpleNamespace(pid=99, returncode=None, stdout=object())

    async def launch(*args, **kwargs):
        assert kwargs["start_new_session"] and kwargs["cwd"] == tmp_path / "run"
        return process

    async def sleep(value):
        if value == 0.3:
            raise asyncio.CancelledError
        assert value == 0.25
        events.append("grace")

    async def wait():
        events.append("wait")

    async def drain(*_):
        events.append("drain")

    def kill(pid, sig):
        events.append((pid, sig))
        process.returncode = -sig

    process.wait = wait
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    monkeypatch.setattr(media_worker, "signal", SimpleNamespace(SIGTERM=15, SIGKILL=9))
    monkeypatch.setattr(media_worker.os, "killpg", kill, raising=False)
    job = SimpleNamespace(path=tmp_path, start=0, drain=drain)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(media_worker.Job.run(job, ["tool"], {}, None, 0, 1))
    assert events == [(99, 15), "grace", (99, 9), "wait", "drain"]


def test_result_stream_close_does_not_read_ahead(monkeypatch):
    data = io.BytesIO(b"x" * ((1 << 20) + 10))
    monkeypatch.setattr(media_spool, "open_regular", lambda _: data)

    async def run():
        result = media_workbench.result_bytes("fixture")
        assert len(await anext(result)) == data.tell() == 1 << 20
        await result.aclose()
        assert data.closed

    asyncio.run(run())


def test_photo_translation_rechecks_reader_on_card_retry(monkeypatch):
    events = []

    def check(_):
        events.append("check")
        if len(events) > 1:
            raise HTTPException(423, {"message": "locked"})

    async def recognize(*args, **kwargs):
        events.append("request")
        raise ocr.Busy("busy")

    async def pause(job, waited):
        events.append(("wait", waited))
        return 2.0, 3.0

    monkeypatch.setattr(ocr, "recognize", recognize)
    monkeypatch.setattr(translate, "_busy", pause)
    job = SimpleNamespace(ocr_conn=object(), ocr_model="test", check_reader=check)
    with pytest.raises(ocr.OcrError, match="locked"):
        asyncio.run(translate._spotted(job, b"photo"))
    assert events == ["check", "request", ("wait", None), "check"]


def test_cancelled_video_sequence_cleans_temps_but_keeps_referenced_input(monkeypatch):
    events = []

    async def operate(*args):
        raise asyncio.CancelledError

    async def remove(*paths):
        events.append(paths)

    def referenced(uid, mid):
        events.append((uid, mid))
        return True

    monkeypatch.setattr(audio, "temp", lambda suffix: suffix)
    monkeypatch.setattr(audio, "_operate", operate)
    monkeypatch.setattr(audio, "remove_temp", remove)
    monkeypatch.setattr(media, "path", lambda _, mid: mid)
    monkeypatch.setattr(media, "referenced", referenced)
    row = {"id": "clip", "media_id": "previous", "user_id": 7}
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(videos._advance(row, None, "current"))
    assert events == [(".mp4", ".png"), (7, "current")]


def test_settle_photo_waits_only_for_owner_until_deadline(monkeypatch):
    now = [0]

    async def pause(seconds):
        now[0] += seconds

    class Pending:
        def done(self):
            return False

    active = SimpleNamespace(user_id=8, task=Pending())
    monkeypatch.setattr(images, "JOBS", {"job": active})
    monkeypatch.setattr(images, "SETTLE_SEC", 2)
    monkeypatch.setattr(images.clock, "NOW", lambda: now[0])
    monkeypatch.setattr(images.clock, "SLEEP", pause)
    assert asyncio.run(images.settle_user(7))
    assert now == [0]
    assert not asyncio.run(images.settle_user(8))
    assert now == [2]


def test_audio_worker_binds_converter_runner_to_verified_job(tmp_path, monkeypatch):
    observed = []
    folder = tmp_path / audio_worker.DIRECTORY / "job-abcdefgh"
    folder.mkdir(parents=True)
    (folder / "0").write_bytes(b"sample")

    async def convert(operation, sources, destination, *, runner):
        assert operation == "compress"
        assert sources == [folder / "0"] and destination == folder / "result.mp3"
        return await runner(["ffmpeg", "-i", "0"])

    async def run(argv):
        observed.append(argv[2:])
        return b"done"

    async def serve():
        reader = asyncio.StreamReader()
        reader.feed_data(b'["job-abcdefgh","compress",1,{}]\n')
        return await audio_worker._serve_job(tmp_path, "verified-tool", reader)

    monkeypatch.setattr(audio, "transcode", convert)
    monkeypatch.setattr(audio, "_run", run)
    assert asyncio.run(serve()) == b"done"
    assert observed == [[str(folder), "--audio", "verified-tool", "-i", "0"]]
    assert folder.exists()


def test_worker_closes_office_if_audio_cannot_start():
    calls = []

    async def stopped():
        calls.append("stopped")

    async def office(_):
        return SimpleNamespace(close=lambda: calls.append("close"), wait_closed=stopped)

    async def fail(_):
        raise OSError("no socket")

    app = SimpleNamespace(office_preview=SimpleNamespace(start=office), audio_worker=SimpleNamespace(start=fail))
    with pytest.raises(OSError, match="no socket"):
        asyncio.run(execute(core.worker_run_services(app, None, SimpleNamespace(task=None), None)))
    assert calls == ["close", "stopped"]


def test_document_permission_rechecked_before_parsing(monkeypatch):
    seen = []

    async def stream():
        yield b"first"
        yield b"last"
        seen.append("done")

    def deny(_):
        seen.append("check")
        raise HTTPException(423)

    monkeypatch.setattr(documents.auth, "recheck", deny)
    monkeypatch.setattr(documents, "_parts", lambda *_: pytest.fail("unexpected parsing"))
    with pytest.raises(HTTPException) as error:
        asyncio.run(documents.read_uploads(SimpleNamespace(stream=stream), 2))
    assert error.value.status_code == 423 and seen == ["done", "check"]


def test_image_form_stops_before_reading_after_limit(monkeypatch):
    async def stream():
        yield b"abcd"
        yield b"e"
        pytest.fail("unexpected read")

    monkeypatch.setattr(image_upload, "MAX_BODY", 5)
    monkeypatch.setattr(image_upload, "MAX_UPLOAD", 4)
    with pytest.raises(image_upload.UploadError) as error:
        asyncio.run(image_upload.read_image_form(SimpleNamespace(stream=stream), max_upload=3))
    assert error.value.status == 413


def test_pdf_job_holds_lock_and_masks_untrusted_exception(monkeypatch):
    async def process(*args):
        assert pdf_tools.WORK.locked()
        raise ValueError("private content")

    monkeypatch.setattr(pdf_tools, "_process", process)
    monkeypatch.setattr(pdf_tools, "WORK", asyncio.Lock())
    with pytest.raises(HTTPException) as error:
        asyncio.run(pdf_tools.execute_pdf("split", None, [], "", 90, False, False, 300, False, "lossless", 0, False))
    assert error.value.status_code == 422
    assert error.value.detail == {"code": "pdf", "message": documents.BROKEN}
    assert not pdf_tools.WORK.locked()


def test_purger_skips_orphans_on_failure_then_retries_and_allows_cancellation(monkeypatch):
    seen = []

    async def purge():
        seen.append("purge")
        if len(seen) == 1:
            raise OSError()

    async def sweep():
        seen.append("sweep")

    async def pause(seconds):
        seen.append(seconds)
        if seen.count(seconds) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(media, "purge", purge)
    monkeypatch.setattr(media, "orphans_due", lambda: True)
    monkeypatch.setattr(media, "sweep_orphans", sweep)
    monkeypatch.setattr(media.clock, "SLEEP", pause)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(media._purge_loop())
    assert seen == ["purge", media.PURGE_SEC, "purge", "sweep", media.PURGE_SEC]


def test_replaced_video_transfer_survives_cancelled_download(monkeypatch):
    active = {}
    replacement = {}

    async def chunks():
        yield b"part"

    async def save(uid, stream, mime, name, *, max_bytes):
        assert uid == 7 and mime == "video/mp4" and name == "clip"
        assert await anext(stream) == b"part"
        await stream.aclose()
        assert active["id"]["received"] == 4
        active["id"] = replacement
        raise asyncio.CancelledError

    monkeypatch.setattr(media, "save_stream", save)
    monkeypatch.setattr(videos, "TRANSFERS", active)
    response = SimpleNamespace(status_code=200, headers={}, aiter_bytes=chunks)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(execute(core.video_receive_download({"id": "id", "user_id": 7}, None, "clip", response)))
    assert active["id"] is replacement


def test_dubbing_discards_short_sample_and_always_removes_file(monkeypatch):
    removed = []

    async def cut(source, target, *, max_sec, start):
        assert (source, target, max_sec, start) == ("src", "clip", 6, 1.75)
        return 4.49

    async def cleanup(sample):
        removed.append(sample)

    monkeypatch.setattr(audio, "to_wav", cut)
    monkeypatch.setattr(audio, "remove_temp", cleanup)
    assert asyncio.run(video_dub._sample("src", "clip", 6, 1750)) is None
    assert removed == ["clip"]


def test_card_snapshot_shared_for_one_task_step_only(monkeypatch):
    calls = []

    def status():
        calls.append(True)
        return {("photo", "one"): {"ahead": len(calls)}}

    async def run():
        assert card.info("photo", "one") == {"ahead": 1}
        assert card.info("photo", "missing") is None
        assert card.info("photo", "one") == {"ahead": 1}
        await asyncio.sleep(0)
        assert card.info("photo", "one") == {"ahead": 2}

    monkeypatch.setattr(card, "_TICK", None)
    monkeypatch.setattr(card, "status", status)
    asyncio.run(run())
    assert card._TICK is None
    assert card.info("photo", "one") == {"ahead": 3}
    assert card.info("photo", "one") == {"ahead": 4}


@pytest.mark.parametrize("fail_at", [None, 445])
def test_path_policy_closes_descriptors_and_stops_before_enter_on_failed_rule(tmp_path, fail_at):
    seen = []

    def syscall(number, *args):
        seen.append(number)
        if number == 444:
            assert args[1:] == (8, 0)
            return 41
        if number == 445:
            assert args[:2] == (41, 1)
            assert args[2]._obj.parent == 42 and args[2]._obj.access == media_sandbox.READ
        if number == 446:
            assert args == (41, 0)
        return -1 if fail_at == number else 0

    def prctl(*args):
        seen.append(args)
        return 0

    def check(code):
        if code < 0:
            raise OSError("denied")
        return code

    library = SimpleNamespace(syscall=syscall, prctl=prctl)
    os_api = SimpleNamespace(O_PATH=1, O_CLOEXEC=2, open=lambda *_: 42, close=lambda fd: seen.append(("close", fd)))
    app = SimpleNamespace(libc=lambda: library, checked=check, os=os_api, ctypes=media_sandbox.ctypes,
                          IO=media_sandbox.IO, PathRule=media_sandbox.PathRule,
                          allowed_paths=lambda *args, **kwargs: {tmp_path: media_sandbox.READ},
                          restrict_sockets=lambda office: seen.append(("sockets", office)))
    if fail_at:
        with pytest.raises(OSError, match="denied"):
            core.worker_restrict_paths(app, tmp_path, False, False, None)
        assert seen == [444, 445, ("close", 42), ("close", 41)]
    else:
        core.worker_restrict_paths(app, tmp_path, False, False, None)
        assert seen == [444, 445, ("close", 42), (38, 1, 0, 0, 0), ("sockets", False), 446, ("close", 41)]


@pytest.mark.parametrize("office", [False, True])
def test_socket_policy_limits_both_calls_and_releases_context(office):
    events = []
    rule = object() if office else None
    names = {b"socket": 1, b"socketpair": 2}

    def add(context, action, number, count, comparison):
        assert (context, action, count) == (123, 0x50000 | 13, int(office))
        assert comparison is rule
        events.append(number)
        return 0

    def load(_):
        events.append("load")
        return -1

    api = SimpleNamespace(seccomp_syscall_resolve_name=names.__getitem__, seccomp_rule_add_array=add,
                          seccomp_load=load, seccomp_release=lambda ctx: events.append(("free", ctx)))
    with pytest.raises(OSError, match="seccomp load"):
        core.worker_filter_sockets(api, 123, rule, 13)
    assert events == [1, 2, "load", ("free", 123)]


def test_audio_listener_keeps_positive_ack_on_late_disconnect(monkeypatch):
    class Lost(Writer):
        async def drain(self):
            raise ConnectionResetError

    async def serve(*args):
        return b"complete"

    async def run():
        slots = asyncio.Semaphore(1)
        client = Lost()
        await audio_worker._serve(None, None, slots, None, client)
        assert client.closed and client.data == b"+complete" and not slots.locked()

    monkeypatch.setattr(audio_worker, "_serve_job", serve)
    asyncio.run(run())


def test_office_busy_reply_does_not_consume_request():
    async def run():
        slots, client = asyncio.Semaphore(0), Writer()
        await office_preview._serve(None, slots, None, client)
        assert client.closed and client.data == bytes(office_preview.SIZE_BYTES)
        assert slots.locked()

    asyncio.run(run())


def test_office_listener_releases_slot_before_draining_pdf(monkeypatch):
    async def render(data, suffix, binary, target):
        assert (data, suffix, binary, target) == (b"source", ".docx", "converter", ".pdf")
        return b"%PDF"

    async def run():
        slots = asyncio.Semaphore(1)

        class Output(Writer):
            async def drain(self):
                assert not slots.locked()

        client = Output()
        source = asyncio.StreamReader()
        source.feed_data(core.office_request(".docx", ".pdf", 6, office_preview.PAIRS, office_preview.LIMIT) + b"source")
        await office_preview._serve("converter", slots, source, client)
        assert client.closed and client.data == (4).to_bytes(4, "big") + b"%PDF"

    monkeypatch.setattr(office_preview, "render", render)
    asyncio.run(run())


def test_broker_malformed_tunnel_closes_and_returns_single_gateway_error():
    async def run():
        broker = media_broker.Broker(None, lambda _: (None, None, {}))
        source, client = asyncio.StreamReader(), Writer()
        source.feed_data(b"P" + b"c" * 32 + b"broken\r\n\r\n")
        await broker.accept(source, client)
        assert not broker.clients and not broker.tunnels and client.closed
        assert client.data.startswith(b"HTTP/1.1 502") and client.data.count(b"HTTP/1.1") == 1

    asyncio.run(run())


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
def test_ocr_slot_releases_on_normal_error_but_not_for_interrupted_page(monkeypatch, error):
    events = []
    connection = SimpleNamespace(base_url="https://ocr.example.org")
    mark = {"photo": 17}
    failure = error()

    async def free(conn):
        assert conn is connection and ocr.EXTERNAL == mark
        events.append("free")

    async def settle():
        assert not ocr.EXTERNAL and ocr.RELEASING == mark
        events.append("settle")

    async def run():
        with pytest.raises(error) as caught:
            async with ocr.borrowed("photo", 17, connection):
                assert ocr.EXTERNAL == mark and not ocr.RELEASING
                assert ocr.LEASED[connection.base_url] is connection
                raise failure
        assert caught.value is failure

    for key in ("EXTERNAL", "RELEASING", "LEASED"):
        monkeypatch.setattr(ocr, key, {})
    monkeypatch.setattr(ocr.speech, "free_card", free)
    monkeypatch.setattr(ocr, "_settle", settle)
    asyncio.run(run())
    assert events == (["free"] if error is asyncio.CancelledError else ["free", "settle"])
    assert not ocr.EXTERNAL and not ocr.RELEASING


def test_audio_listener_cancellation_releases_the_converter_slot(monkeypatch):
    entered = []

    async def serve(*args):
        entered.append(True)
        await asyncio.Future()

    async def run():
        slots, client = asyncio.Semaphore(1), Writer()
        task = asyncio.create_task(audio_worker._serve(None, None, slots, None, client))
        await asyncio.sleep(0)
        assert entered and slots.locked()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert client.closed and not client.data and not slots.locked()

    monkeypatch.setattr(audio_worker, "_serve_job", serve)
    asyncio.run(run())


def test_office_listener_missing_binary_does_not_touch_socket(tmp_path, monkeypatch):
    path = tmp_path / office_preview.SOCKET
    path.touch()
    monkeypatch.setattr(office_preview.shutil, "which", lambda _: None)
    assert asyncio.run(office_preview.start(tmp_path)) is None
    assert path.is_file()


def test_workbench_expiration_skips_uploads_held_by_request(tmp_path, monkeypatch):
    busy, idle = tmp_path / ("a" * 32), tmp_path / ("b" * 32)
    for path in (busy, idle):
        path.mkdir()
        media_spool.write(path / "status.json", {"state": "uploading"})
        media_spool.write(path / "job.json", {"owner": 7})
        os.utime(path / "status.json", (100, 100))
    monkeypatch.setattr(media_workbench, "time", SimpleNamespace(time=lambda: 101 + media_spool.UPLOAD_IDLE))
    monkeypatch.setattr(media_workbench, "STAGED", {busy})
    monkeypatch.setattr(media_spool, "jobs", lambda root: iter([busy, idle]))
    monkeypatch.setattr(media_workbench.shutil, "disk_usage", lambda _: SimpleNamespace(free=media_spool.DISK_FLOOR))
    media_workbench.check_queue(tmp_path, 7)
    assert media_spool.status(busy)["state"] == "uploading" and not (busy / "cancel").exists()
    assert media_spool.status(idle)["state"] == "cancelled" and (idle / "cancel").exists()


def test_library_access_checked_after_read_before_quota(monkeypatch):
    seen = []

    def read(root, uid):
        seen.append((root, uid))
        return {}

    def denied(request):
        seen.append("check")
        raise HTTPException(423)

    monkeypatch.setattr(media_workbench.library, "read", read)
    monkeypatch.setattr(media_workbench.auth, "recheck", denied)
    monkeypatch.setattr(media_workbench.library, "usage", lambda _: pytest.fail("unexpected quota check"))
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=9)))
    with pytest.raises(HTTPException) as error:
        asyncio.run(media_workbench.check_library(request, "folder"))
    assert error.value.status_code == 423 and seen == [("folder", 9), "check"]


def test_photo_slot_timeout_is_optional_only_for_background_release(monkeypatch):
    async def unavailable(*_):
        raise TimeoutError

    monkeypatch.setattr(images, "release_targets", lambda _: {"slot": "model"})
    monkeypatch.setattr(images, "release", unavailable)
    connection = SimpleNamespace(kind="srvllm")
    assert not asyncio.run(images.free_models(connection))
    with pytest.raises(images.JobError):
        asyncio.run(images._prepare_slots(connection, None, True))


def test_broker_shutdown_waits_for_clients_before_unlinking(tmp_path):
    async def run():
        events = []
        socket = tmp_path / "socket"
        socket.touch()

        async def running():
            try:
                await asyncio.Future()
            finally:
                events.append("released")

        async def stopped():
            assert socket.exists()
            events.append("stopped")

        broker = media_broker.Broker(socket, None)
        broker.server = SimpleNamespace(close=lambda: events.append("close"), wait_closed=stopped)
        task = asyncio.create_task(running())
        broker.clients.add(task)
        await asyncio.sleep(0)
        await broker.close()
        assert task.cancelled() and not socket.exists() and events == ["close", "released", "stopped"]

    asyncio.run(run())


def test_sample_service_rechecks_recipient_for_each_request(monkeypatch):
    seen = []

    def external(url):
        seen.append(url)
        return len(seen) > 1

    monkeypatch.setenv("STUDIO_SAMPLE_TTS_URL", "https://service.example.org")
    monkeypatch.setattr(sample_tools.cleaner_route, "is_external_url", external)
    monkeypatch.setattr(sample_tools.auth, "recheck", lambda _: None)
    monkeypatch.setattr(sample_tools.upstream, "stream", lambda *_args, **_kw: pytest.fail("unexpected request"))
    send = sample_tools.service("speech", object())
    with pytest.raises(HTTPException) as error:
        asyncio.run(send("/speech"))
    assert error.value.status_code == 403 and error.value.detail["code"] == "internal"
    assert seen == ["https://service.example.org"] * 2


def test_sample_service_rechecks_session_after_closing_before_decoding(monkeypatch):
    events = []

    def check(_):
        events.append("check")
        if "closed" in events:
            raise HTTPException(423)

    async def data():
        yield b"invalid JSON"

    @asynccontextmanager
    async def stream(*args, **kwargs):
        events.append("open")
        try:
            yield SimpleNamespace(raise_for_status=lambda: None, aiter_bytes=data)
        finally:
            events.append("closed")

    async def submit(send, *_):
        return await send("/speech")

    monkeypatch.setenv("STUDIO_SAMPLE_TTS_URL", "https://service.example.org")
    monkeypatch.setattr(sample_tools.cleaner_route, "is_external_url", lambda _: False)
    monkeypatch.setattr(sample_tools.auth, "recheck", check)
    monkeypatch.setattr(sample_tools.upstream, "stream", stream)
    monkeypatch.setattr(sample_tools, "voice", submit)
    with pytest.raises(HTTPException) as error:
        asyncio.run(sample_tools.run(object(), "voice-sample", [], {"confirmed": True}))
    assert error.value.status_code == 423
    assert events == ["check", "open", "closed", "check"]


def test_speech_submission_rechecks_permissions_after_leaving_mcp(monkeypatch):
    events = []

    def check(uid):
        events.append(uid)
        if "closed" in events:
            raise HTTPException(423)

    @asynccontextmanager
    async def tool(uid, section, source):
        assert (uid, section, source["tool"]) == (7, "speech", "say")
        events.append("opened")
        try:
            yield None, {"schema": {"properties": {"text": {"maxLength": 120}}}}, None
        finally:
            events.append("closed")

    monkeypatch.setattr(speeches.operations, "check", check)
    monkeypatch.setattr(mcp_sections, "media_tool", tool)
    monkeypatch.setattr(mcp_sections, "media_source_header", lambda _: SimpleNamespace(voice_id=None))
    monkeypatch.setattr(mcp_sections, "pin_media_source", lambda *_: {"arguments": {}, "tool": "say"})
    body = speeches.SpeechIn(text="sample", voice="test")
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=7)))
    with pytest.raises(HTTPException) as error:
        asyncio.run(speeches._submit(body, request))
    assert error.value.status_code == 423 and events == [7, "opened", "closed", 7]


def test_failed_broker_start_does_not_replace_active_instance(tmp_path, monkeypatch):
    existing = object()

    async def fail(self):
        raise OSError("no socket")

    monkeypatch.setattr(media_workbench, "BROKER", existing)
    monkeypatch.setattr(media_spool, "root", lambda: tmp_path)
    monkeypatch.setattr(media_broker.Broker, "start", fail)
    with pytest.raises(OSError, match="no socket"):
        asyncio.run(media_workbench.start_broker())
    assert media_workbench.BROKER is existing
