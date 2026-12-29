"""Проверки повторной отправки, смены получателя и целостности потоков."""
from contextlib import closing
import sqlite3
import struct
from types import SimpleNamespace

from fastapi import HTTPException
import httpx
import pytest

import chat
import chat_dialogs
import chat_pending
import knowledge
import mcp_client
from studio_native import core


def test_protected_chat_rechecks_connection_before_any_upload(monkeypatch):
    row = {"connection_id": 1, "protected_used": 1, "model": "m", "mcp_ids": "[]"}
    monkeypatch.setattr(chat, "_chat_connection", lambda uid, cid: SimpleNamespace(id=cid))
    monkeypatch.setattr(chat.protected_policy, "api_model_trusted", lambda conn: False)
    monkeypatch.setattr(chat, "_free_attachments", lambda *_args, **_kw: pytest.fail("read protected upload"))
    with pytest.raises(HTTPException) as denied:
        core.chat_api_input(7, row, chat.TurnIn(text="text"))
    assert denied.value.status_code == 409 and denied.value.detail["code"] == "protected"


def test_changing_model_during_mcp_catalog_lookup_discards_settings(monkeypatch):
    row = {"id": "c", "connection_id": None, "mcp_model_sid": 9, "model": "first"}
    monkeypatch.setattr(chat_dialogs, "_chat_row", lambda *_: dict(row))
    monkeypatch.setattr(chat_dialogs, "_chat_connection", lambda *_: None)
    body = chat_dialogs.ChatPatch(thinking=False)
    returning, prior, changes = core.chat_change_input(7, "c", body)
    assert not returning and prior is None
    target = core.chat_change_target(7, "c", body, prior, changes)
    assert target[3] == 9
    row["model"] = "second"
    with pytest.raises(HTTPException) as conflict:
        core.chat_apply_changes(None, 7, body, changes, target, (None, None), chat_pending)
    assert conflict.value.detail["code"] == "changed" and not changes


def test_pause_receipt_is_bound_to_both_card_and_selected_answer():
    body = chat_pending.PendingIn(action="answer", answer="да", request_id="r" * 16)
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE chat_turn_requests(chat_id, request_id, fingerprint, user_message_id, assistant_message_id);
            CREATE TABLE messages(id, chat_id, unchosen);
            INSERT INTO messages VALUES ('a', 'c', 0);
        """)
        db.execute("INSERT INTO chat_turn_requests VALUES ('c', ?, ?, 'u', 'a')",
                   (body.request_id, core.pending_signature("p", body)))
        assert core.chat_pause_receipt(db, "c", "p", body) == {
            "replayed": True, "assistant_message_id": "a", "user_message_id": "u"}
        with pytest.raises(HTTPException) as conflict:
            core.chat_pause_receipt(db, "c", "another", body)
        assert conflict.value.detail["code"] == "request_conflict"
        db.execute("UPDATE messages SET unchosen=1")
        with pytest.raises(HTTPException) as gone:
            core.chat_pause_receipt(db, "c", "p", body)
        assert gone.value.detail["code"] == "request_gone"


def test_mcp_catalog_rechecks_both_tools_without_reading_hidden_server():
    def forbidden(*_args, **_kwargs):
        pytest.fail("queried a hidden server")

    def allowed(uid, sid, name):
        return name != "llm_ask"

    tools = [{"name": "models_list"}, {"name": "llm_ask"}]
    assert core.mcp_chat_offer(1, 2, tools, False, (allowed, forbidden, forbidden)) is None
    assert core.mcp_chat_window_item(1, 2, False, allowed, forbidden) is None
    assert core.mcp_chat_window_item(1, 2, True, forbidden, forbidden) is None


def test_mcp_access_revoked_while_preparing_files_prevents_speech_queue():
    def unexpected(*_):
        pytest.fail("query after access denial")

    checks = (lambda *_: None), (lambda *_: False), unexpected, unexpected
    with pytest.raises(HTTPException) as denied:
        core.mcp_task_ready(SimpleNamespace(uid=2, sid=5), SimpleNamespace(tool="speak"),
                            {}, {}, ["a", "b"], mcp_client, checks)
    assert denied.value.status_code == 422 and denied.value.detail["code"] == "invalid"


def test_artifact_range_replaces_or_drops_session_range_case_insensitively():
    session = SimpleNamespace(headers=lambda **_: {"range": "bytes=0-8", "ACCEPT-ENCODING": "gzip"})
    request = SimpleNamespace(headers={})
    assert core.mcp_artifact_headers(session, request, httpx.Headers) == {"accept-encoding": "identity"}
    request.headers["range"] = "bytes=3-"
    assert core.mcp_artifact_headers(session, request, httpx.Headers)["range"] == "bytes=3-"
    request.headers["range"] = "bytes=1-2,4-5"
    assert core.mcp_artifact_headers(session, request, httpx.Headers) is None
    reply = SimpleNamespace(status_code=416, headers={"content-range": "bytes */1", "content-length": "9"})
    assert core.mcp_artifact_response(reply, "text/plain", "doc", 10, set(), None, (mcp_client.refused, "gone")) == {
        "content-range": "bytes */1"}


def test_embedding_batch_order_and_partial_failure_preserve_previous_results():
    source = {"embed_model": "local"}
    _, requests = core.knowledge_embedding_requests((source, None), ["a", "b", "c"], 2, knowledge.SourceError)
    assert [r["input"] for r in requests] == [["a", "b"], ["c"]]
    result = []
    items = [{"index": 1, "embedding": [0, 3]}, {"index": 0, "embedding": [4, 0]}]
    core.knowledge_embedding_reply(result, requests[0], {"data": items}, knowledge.SourceError)
    expected = [struct.pack("=ff", 1, 0), struct.pack("=ff", 0, 1)]
    assert result == expected
    items[0]["embedding"] = "invalid"
    with pytest.raises(knowledge.SourceError, match="shape"):
        core.knowledge_embedding_reply(result, requests[0], {"data": items}, knowledge.SourceError)
    assert result == expected


def test_share_history_rejects_repeated_cursor_and_cross_page_overflow():
    def refuse(status, code, words):
        return HTTPException(status, {"code": code, "message": words})

    pages = core.ChatSharePages()
    assert pages.before is None
    assert not pages.accept({"items": [{"role": "user"}], "start": 2}, 1024, 2, refuse)
    with pytest.raises(HTTPException) as stale:
        pages.accept({"items": [], "start": 2}, 1024, 2, refuse)
    assert stale.value.status_code == 502 and pages.before == 2
    with pytest.raises(HTTPException) as large:
        pages.accept({"items": [{}, {}], "start": 0}, 1024, 2, refuse)
    assert large.value.status_code == 413 and pages.before == 2


def test_chat_archive_keeps_remote_budget_and_cancels_between_read_and_delivery():
    writer = SimpleNamespace(entry=lambda name, *_: name, end=lambda: b"finished")
    live = True
    archive = core.ChatArchive(writer, lambda: live, b"chat", [("a.txt", "a", 3, 10)], 12)
    assert archive.start(b"chat", 10) == "chat.md"
    assert archive.entry("a.txt", 10, 0, 3, False) == "files/a.txt"
    assert archive.next_size(4) == 3 and archive.accept(b"abc") and archive.next_size(4) == 0
    assert archive.room == 5
    assert archive.entry("A.txt", 11, 0, 4, True) == "files/A (2).txt"
    assert archive.room == 1 and archive.next_size(2) == 2
    live = False
    assert not archive.accept(b"ab") and archive.end() is None


def test_snapshot_revalidates_on_each_read_and_fails_closed_for_overlong_block():
    seen = []
    checks = "link", "session", lambda *args: seen.append(args)
    assert core.personal_snapshot_sent(b"a", 3, checks) == 2
    with pytest.raises(OSError):
        core.personal_snapshot_sent(b"bcd", 2, checks)
    assert seen == [("link", "session"), ("link", "session")]


def test_mcp_invocation_rechecks_protection_before_marking_tool_as_reached():
    session = SimpleNamespace(sid=5)
    calls = {"invoke": (session, "tool", "server", {"name": "tool"})}
    row = {"protected_used": False}
    tools = SimpleNamespace(calls=calls, _check_call=lambda *_: ({"protected": False}, row),
                            protected=set(), reached=set())
    step = {}
    command = core.mcp_invocation(tools, "invoke", '{"url":"https://example.test/"}', False, step)
    assert command.payload()["name"] == "tool" and not tools.reached
    row["protected_used"] = True
    with pytest.raises(HTTPException) as denied:
        command.reached()
    assert denied.value.detail["code"] == "protected"
    assert not tools.reached and "sid" not in step
    text = core.mcp_invocation(tools, "invoke", '{"query":"foo"}', False, step)
    assert text.payload()["arguments"] == {"query": "foo"}
    text.reached()
    assert tools.reached == {5} and step["sid"] == 5


def test_mcp_reply_stream_keeps_jsonrpc_error_for_catalog_invalidation():
    session = SimpleNamespace(error=None)
    reply = core.McpReply("application/json", 100, 8, 2)
    assert reply.receive(session, b'{"jsonrpc":"2.0","id":2,"error":{"code":-32601}}', mcp_client.refused) is None
    with pytest.raises(HTTPException):
        reply.receive(session, None, mcp_client.refused)
    assert session.error == {"code": -32601}
