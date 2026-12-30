"""Контракты разделов и очередей MCP, не требующие сети."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import mcp_client
from studio_native import core


def test_transcript_source_precedence_and_srt_fallback():
    data = {"segments": [{"start": 2, "end": 3, "speaker": "b", "text": "Первая"},
                         {"start": 3, "end": 4, "speaker": "b", "text": "вторая"},
                         {"start": 5, "end": 6, "speaker": "a", "text": "Третья"}]}
    assert core.mcp_transcript_turns(data, "Speaker 8: другой текст") == [
        {"start": 2, "end": 4, "speaker": "Собеседник 1", "text": "Первая вторая"},
        {"start": 5, "end": 6, "speaker": "Собеседник 2", "text": "Третья"}]
    assert core.mcp_transcript_turns({}, "Speaker 8: текст")[0]["speaker"] == "Собеседник 8"
    assert core.mcp_transcript_turns({}, "без меток") is None
    assert core.mcp_transcript_turns(None, "без меток") == []
    assert core.mcp_srt_turns("1\n00:00:01,000 --> 00:00:04,000\nSpeaker 2: речь") == [
        {"start": 1, "end": 4, "speaker": "Собеседник 2", "text": "речь"}]


def test_download_plan_uses_contract_path_and_local_basename():
    aid = "art_" + "a" * 32
    item = {"id": aid, "mime_type": "text/plain", "name": r"other\file.SRT", "download_path": f"/artifacts/{aid}/content"}
    audio = item | {"mime_type": "audio/mpeg", "name": "sound"}
    data = {"artifacts": [item | {"id": "art_" + "b" * 32}, item, audio]}
    result = {"structuredContent": data}
    assert core.mcp_srt_id(data, "application/x-subrip") == aid
    assert core.mcp_transcript_files(result, {"text/plain"}, "application/x-subrip") == [
        ((aid, "text/plain", item["name"]), "file.SRT")]
    assert core.mcp_audio_files(result) == [(aid, "audio/mpeg", "sound")]


def test_media_status_ui_and_waiting_worker():
    def progress(status, wait):
        body = {"structuredContent": {"status": status, "error": {"message": "отказ"}}}
        return core.mcp_media_progress(body, {"running"}, wait, mcp_client.refused)

    assert progress("completed", True) is None
    assert progress("running", True)["active"]
    assert progress("cancelled", False) == {"status": "cancelled", "active": False, "error": "отказ"}
    with pytest.raises(HTTPException) as error:
        progress("cancelled", True)
    assert error.value.detail["message"] == "отказ"
    with pytest.raises(HTTPException) as error:
        progress(None, False)
    assert error.value.detail["message"] == "MCP вернул неверное состояние задания"


def test_copy_queue_respects_source_and_reuses_only_completed_downloads():
    task = SimpleNamespace(protected=False, deadline=600, part=1, part_deadline=41, steps=[
        {"sid": 1, "stamp": "old", "files": [{"aid": "a", "local_media": "stale"}]},
        {"sid": 1, "stamp": "new", "files": [{"path": "b", "local_media": "existing"}]}])
    files = [{"path": "b"}, {"aid": "a"}, {"aid": "a"}, {"aid": "a"}]
    step = {"sid": 1, "stamp": "new", "files": files}
    _, timeout, queue = core.McpResultCopies.plan(task, step, lambda *_: {}, HTTPException, "error", lambda: 40, 120)
    assert timeout == 1
    assert next(queue)[1] is files[1]
    assert files[0]["local_media"] == "existing"
    # Первая попытка передачи «a» не удалась. Повторяем для следующего вхождения.
    key, entry = next(queue)
    assert entry is files[2]
    entry["local_media"] = "received"
    queue.saved(key, entry)
    assert list(queue) == []
    assert files[3]["local_media"] == "received"


def test_model_inventory_resumes_with_current_access():
    seen = []
    available = {}
    allowed = True

    def offers(section, listed, *, uid, sid):
        seen.append((section, uid, sid))
        return [{"name": "read_document", "schema": {"properties": {"model": {"type": "string"}}}}]

    inventory = (iter(["chat", "ocr", "speech"]), [{"name": "services_list"}], (7, 5), available,
                 (128, 256), (offers, lambda *_: allowed))
    pending = core.mcp_model_inventory(*inventory, None)
    assert seen == [("ocr", 7, 5)]
    allowed = False
    data = {"services": {"ocr": {"models": ["ocr-a"]}, "tts": {"models": ["tts-b"]}}}
    assert core.mcp_model_inventory(*inventory, (pending, data)) is None
    assert seen == [("ocr", 7, 5), ("speech", 7, 5)]
    assert available == {"ocr": ["ocr-a"]}


def test_job_contract_requires_both_tool_permissions():
    session = SimpleNamespace(uid=2, sid=3)
    calls = []

    def allowed(uid, sid, tool):
        calls.append((uid, sid, tool))
        return tool == "job_list"

    with pytest.raises(HTTPException) as error:
        core.mcp_job_access(session, True, allowed, HTTPException)
    assert error.value.status_code == 404
    assert calls == [(2, 3, "job_list"), (2, 3, "job_result")]
    assert core.mcp_job_request("", False, HTTPException) == {}
    jid = "job_" + "a" * 32
    assert core.mcp_job_request(jid, False, HTTPException) == {"X-Studio-Jobs-Cursor": jid}
    assert core.mcp_job_request(jid, True, HTTPException) == {"job_id": jid}
    with pytest.raises(HTTPException) as error:
        core.mcp_job_request(jid + "0", False, HTTPException)
    assert error.value.status_code == 422


def test_chunk_transfer_rechecks_access_and_requires_acknowledgement():
    aid = "art_" + "b" * 32
    plan = {"structuredContent": {"id": aid, "chunk_size": 65536, "upload_path": "/unused"}}
    allowed = True
    checks = (lambda r: r["structuredContent"], lambda: allowed, mcp_client.refused)
    transfer = core.McpChunkTransfer(plan, b"abc", 2, 30, checks)
    assert transfer.request() == ("PATCH", f"/artifacts/{aid}/content", {
        "content": b"ab", "headers": {"Content-Range": "bytes 0-1/3"}, "timeout": 31})
    with pytest.raises(HTTPException):
        transfer.accept(200, {"id": aid, "received": 1}, pytest.fail)
    assert transfer.request()[2]["content"] == b"ab"
    assert transfer.accept(200, {"id": aid, "received": 2}, pytest.fail) is None
    assert transfer.request()[2]["content"] == b"c"
    assert transfer.accept(200, {"id": aid, "received": 3}, pytest.fail) is None
    allowed = False
    with pytest.raises(HTTPException):
        transfer.request()


def test_result_copy_rolls_back_both_references_on_database_failure():
    task = SimpleNamespace(user_id=5, chat_id="c")
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.executescript("""
            CREATE TABLE project_files(chat_id, media_id);
            CREATE TABLE chat_result_media(chat_id, media_id);
            CREATE TRIGGER reject_copy BEFORE INSERT ON chat_result_media
            BEGIN SELECT RAISE(ABORT, 'failure'); END;
        """)

        def save(uid, chat, pairs, *, server_id):
            assert (uid, chat, server_id) == (5, "c", 2)
            db.execute("INSERT INTO project_files VALUES(?, ?)", (chat, pairs[0][1]))

        actions = (lambda uid: None, lambda *_: {}, save)
        with pytest.raises(sqlite3.IntegrityError):
            core.mcp_publish_copy(db, task, {"sid": 2}, "mid", "result", actions)
        assert not db.in_transaction
        assert db.execute("SELECT COUNT(*) FROM project_files").fetchone()[0] == 0
