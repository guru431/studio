"""Small deterministic checks for process, file and MCP policy boundaries."""
import asyncio
import threading

import pytest

import async_file
import chat_artifacts
import markdown_parser
import mcp_catalog_policy
import media_proxy
import media_broker
import media_sandbox
import media_spool
import security
import state


def test_cancelled_file_operation_disposes_after_the_thread_returns():
    async def check():
        entered = asyncio.Event()
        release = threading.Event()
        disposed = []
        loop = asyncio.get_running_loop()
        def acquire():
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5)
            return "opened"
        task = asyncio.create_task(async_file.file_io(acquire, dispose=disposed.append))
        await entered.wait()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert disposed == ["opened"]
    asyncio.run(check())


def test_text_fragments_preserve_formatting_and_named_artifacts():
    text = "An *emphasized* phrase. " * 64
    assert markdown_parser.parser().render(text).count("<em>emphasized</em>") == 64
    assert chat_artifacts.collect(text + "\n\n```text file=example.txt\nExample\n```") == [
        ("example.txt", "text/plain", b"Example\n")]


def test_artifact_collection_keeps_prose_with_emphasis_in_a_bounded_working_set():
    import time
    import tracemalloc
    answer = ("*A small note* about a project. " * 256) + "\n\n```text file=example.txt\nExample\n```"
    tracemalloc.start()
    start = time.process_time()
    try:
        assert chat_artifacts.collect(answer) == [("example.txt", "text/plain", b"Example\n")]
        assert tracemalloc.get_traced_memory()[1] < 4 << 20
        assert time.process_time() - start < 1
    finally:
        tracemalloc.stop()


def test_media_proxy_override_and_unreadable_token(studio, monkeypatch):
    monkeypatch.setenv("STUDIO_MEDIA_DOWNLOAD_PROXY", "https://proxy.example.net:443")
    assert media_proxy.server().configured
    media_proxy.save_server("")
    assert media_proxy.server() is None
    assert media_proxy.unseal(b"invalid") == ""


def test_catalog_inventory_observation_and_contract_changes(studio):
    tool = {"name": "example", "inputSchema": {"type": "object"}}
    for wrong in ([{}], [tool, tool]):
        with pytest.raises(ValueError):
            mcp_catalog_policy.inventory(wrong)
    catalog = mcp_catalog_policy.inventory([tool])
    sid = state.DB.execute("INSERT INTO mcp_servers(name,url,secret_enc) VALUES(?,?,?)",
                           ("Example", "https://example.net", security.encrypt("{}"))).lastrowid
    assert mcp_catalog_policy.observe(sid, catalog)
    assert not mcp_catalog_policy.observe(sid, catalog)
    for extra in ({"outputSchema": {"type": "string"}}, {"_meta": {"version": 2}}):
        assert mcp_catalog_policy.state_for(tool | extra, "confirm", catalog) == "confirm"


def test_worker_result_name_is_relative_and_opened_as_a_regular_file(tmp_path):
    name = media_spool.relative_name("folder/output.txt")
    (tmp_path / name.parent).mkdir()
    (tmp_path / name).write_bytes(b"sample")
    with media_spool.open_regular(tmp_path / name) as stream:
        assert stream.read() == b"sample"
    with pytest.raises(ValueError):
        media_spool.relative_name("../output.txt")


def test_sandbox_grants_only_job_data_directories(tmp_path):
    rules = media_sandbox.allowed_paths(tmp_path)
    assert tmp_path not in rules and tmp_path / "job.json" not in rules
    assert rules[tmp_path / "inputs"] == media_sandbox.READ
    for folder in ("run", "home", "output"):
        assert rules[tmp_path / folder] & media_sandbox.WRITE
        assert not rules[tmp_path / folder] & (1 << 12)


def test_service_relay_injects_its_own_key_for_a_configured_job(monkeypatch):
    class Writer:
        def __init__(self):
            self.data = bytearray()
        def write(self, data):
            self.data.extend(data)
        async def drain(self):
            pass
        def close(self):
            pass
        def can_write_eof(self):
            return False

    async def check():
        upstream = Writer()
        response = asyncio.StreamReader()
        response.feed_data(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        response.feed_eof()
        async def connect(host, port, **kwargs):
            assert (host, port) == ("asr.example.net", 8080)
            return response, upstream
        monkeypatch.setattr(media_broker, "connect", connect)
        output = Writer()
        await media_broker.service_request([b"GET /studio-asr/0/speech/limits HTTP/1.1",
            b"Authorization: Bearer local-fixture", b"", b""],
            {"asr": "http://asr.example.net:8080", "asr_key": "service-fixture"}, asyncio.StreamReader(), output)
        assert b"GET /speech/limits HTTP/1.1" in upstream.data
        assert b"Authorization: Bearer service-fixture\r\n" in upstream.data and b"local-fixture" not in upstream.data
        assert output.data.endswith(b"ok")
    asyncio.run(check())
