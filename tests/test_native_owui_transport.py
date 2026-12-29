"""Смена состояния сокета, подтверждение отправки и защита событий Open WebUI."""
import logging
from types import SimpleNamespace

from fastapi import HTTPException
import httpx
import pytest

from studio_native import core


def test_socket_joins_once_and_resumes_only_previous_message_ids():
    link = SimpleNamespace(sid=None, turns={"old": "chat", "draft": ""}, started={"old": 1})
    assert core.owui_socket_step(link, "2", "token", "no", ConnectionError) == ("3", None)
    with pytest.raises(ConnectionError, match="sid"):
        core.owui_socket_step(link, '40{}', "token", "no", ConnectionError)
    assert link.sid is None
    assert core.owui_socket_step(link, '40{"sid":"socket"}', "token", "no", ConnectionError) == (None, {"chat"})
    assert link.sid == "socket" and link.sent_token == "token"
    pending = core.owui_pending_ids(link.turns, "chat")
    link.turns["new"] = "chat"
    link.started["new"] = 2
    core.owui_socket_resume(link, pending, httpx.Response(200, json={"task_ids": []}), lambda res: res.json())
    assert link.turns == {"draft": "", "new": "chat"} and link.started == {"new": 2}


def test_session_check_precedes_sse_body_and_bad_json_does_not_close_stream():
    feed = core.OwuiFeed(0, 5)
    closed = object(), "end"
    session = ("digest", 5, 7)
    assert feed.step({"type": "x", "value": float("nan")}, 1, closed, session, pytest.fail) is None
    assert feed.step(None, 2, closed, session, lambda *args: args == session) == (": ping\n\n", False)
    assert feed.step({"type": "x", "private": "text"}, 7, closed, session, lambda *_: False) == ("end", True)
    assert feed.step(closed[0], 8, closed, session, pytest.fail) == ("end", True)


def test_open_webui_hides_foreign_file_and_refuses_unsafe_upload_id(caplog):
    account = SimpleNamespace(id=4, version="0.13.4")
    replies = core.OwuiResponses(HTTPException, logging.getLogger("studio"), ({}, {}, {}), ({}, {"code": "missing"}))
    with pytest.raises(HTTPException) as exc:
        replies.file(account, httpx.Response(401))
    assert exc.value.status_code == 404 and exc.value.detail == {"code": "missing"}
    with pytest.raises(HTTPException) as exc:
        replies.upload(account, httpx.Response(200, json={"id": "../sensitive"}), {})
    assert exc.value.status_code == 502 and exc.value.detail["code"] == "owui_shape"
    assert "sensitive" not in caplog.text


def test_parallel_open_webui_logins_charge_only_bad_credentials():
    history = {}

    def attempt():
        return core.OwuiAttempt(history, 4, lambda: 10, (30, 2, {"code": "locked"}), HTTPException,
                                logging.getLogger("studio"))

    with attempt():
        with pytest.raises(HTTPException):
            with attempt():
                raise HTTPException(422, {"code": "owui_login"})
        with pytest.raises(HTTPException) as exc:
            with attempt():
                pytest.fail("the third login must be throttled")
        assert exc.value.status_code == 429
    with pytest.raises(ConnectionError):
        with attempt():
            raise ConnectionError
    assert history[4] == [10]
