"""Таймеры соединений и загрузок Open WebUI с управляемыми часами."""
import asyncio
import logging
from types import SimpleNamespace

from fastapi import HTTPException
import httpx
import pytest

from studio_native import core


def test_backoff_can_be_interrupted_without_forgetting_attempt_count():
    link = SimpleNamespace(state="connecting", wake=asyncio.Event(), _idle=lambda: False)
    core.owui_hurry(link)
    assert not link.wake.is_set()
    link.state = "down"
    assert core.owui_reconnect(link, 0, 3) == (1, True)
    core.owui_hurry(link)
    assert core.owui_reconnect(link, 1, 3) == (2, False)
    assert core.owui_reconnect(link, 2, 3) == (3, True)
    link._idle = lambda: True
    assert core.owui_reconnect(link, 3, 3) is None


def test_pending_upload_expires_at_deadline_but_terminal_status_has_priority():
    logger = logging.getLogger("studio")
    replies = core.OwuiResponses(HTTPException, logger, ({}, {}, {}), ({}, {}))
    account = SimpleNamespace(id=1)

    def receive(state, at):
        response = httpx.Response(200, json={"status": state})
        return job.receive(account, response, lambda: at, (replies.status, {}), replies.ok,
                           (logger, HTTPException, {"code": "slow"}))

    job = core.OwuiUpload("f", "document", False, 10, 5)
    assert receive("pending", 14)
    with pytest.raises(HTTPException) as exc:
        receive("pending", 15)
    assert exc.value.status_code == 504
    job = core.OwuiUpload("f", "document", False, 10, 5)
    assert not receive("failed", 15)
    assert not job.pending
