"""Сверка отказов входа, загрузки и подтверждения паузы Open WebUI."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_refused_login_does_not_read_response():
    for module in reference, core:
        for code in (400, 401, 403):
            assert module.owui_login_result(None, SimpleNamespace(status_code=code), pytest.fail, pytest.fail) == ("login", None)


def test_upload_content_kind_and_filenames():
    for mime in ("image/png", "text/plain", "application/octet-stream"):
        args = {"x-studio-name": "a", "content-type": mime}, b"body", str, str.upper
        assert core.owui_upload_request(*args) == reference.owui_upload_request(*args)


def test_approval_and_rejection_release_different_state():
    for module in reference, core:
        acc = SimpleNamespace(id=1)
        released = []
        link = SimpleNamespace(WAITING={(1, "chat"): 1}, untrack=lambda *a: released.append(a))

        def run(status, tasks):
            return module.owui_resolved(acc, "chat", "message", SimpleNamespace(status_code=status),
                                        link, (lambda *a: None, {}), lambda *a: {"task_ids": tasks})

        assert run(200, []) and link.WAITING and released == [(1, "message")]
        assert run(200, ["task"]) and not link.WAITING
        link.WAITING[1, "chat"] = 1
        assert not run(409, []) and not link.WAITING
