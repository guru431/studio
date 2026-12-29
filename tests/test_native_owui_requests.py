"""Сверка отказов входа, загрузки и подтверждения паузы Open WebUI."""
from types import SimpleNamespace

import pytest

from studio_native import core


def test_refused_login_does_not_read_response():
    for code in (400, 401, 403):
        assert core.owui_login_result(None, SimpleNamespace(status_code=code), pytest.fail, pytest.fail) == ("login", None)


def test_upload_content_kind_and_filenames(golden):
    for mime in ("image/png", "text/plain", "application/octet-stream"):
        args = {"x-studio-name": "a", "content-type": mime}, b"body", str, str.upper
        golden.check("owui_upload_request", core.owui_upload_request(*args))


def test_approval_and_rejection_release_different_state():
    acc = SimpleNamespace(id=1)
    released = []
    link = SimpleNamespace(WAITING={(1, "chat"): 1}, untrack=lambda *a: released.append(a))

    def run(status, tasks):
        return core.owui_resolved(acc, "chat", "message", SimpleNamespace(status_code=status),
                                    link, (lambda *a: None, {}), lambda *a: {"task_ids": tasks})

    assert run(200, []) and link.WAITING and released == [(1, "message")]
    assert run(200, ["task"]) and not link.WAITING
    link.WAITING[1, "chat"] = 1
    assert not run(409, []) and not link.WAITING
