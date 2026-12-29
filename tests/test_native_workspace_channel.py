"""Границы жизненного цикла просьбы, снимка файла и ZIP рабочего места."""
from base64 import b64encode
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

from fastapi import HTTPException
import pytest

from studio_native import core


def refuse(status, code, message, **extra):
    return HTTPException(status, {"code": code, "message": message, **extra})


@pytest.fixture
def files():
    return core.WorkspaceFiles(32, refuse, ("path", "invalid", "odd", "large", "raw"))


def test_rejected_phone_confirmation_releases_only_this_reservation():
    stopped = []
    link = SimpleNamespace(hello={"android_v1": True}, metadata_reads=3)

    def complete(data):
        core.workspace_end_call(link, 7, {"studio_turn": "local"}, True, data,
                                lambda *args: stopped.append(args), refuse)

    complete({"turn": "local"})
    assert stopped == [] and link.metadata_reads == 2
    with pytest.raises(HTTPException) as exc:
        complete({"turn": "other"})
    assert exc.value.detail["code"] == "conflict" and link.metadata_reads == 1
    complete(None)
    assert stopped == [(7, "local"), (7, "local")] and link.metadata_reads == 0


def test_session_expiration_wins_over_private_bridge_error():
    request = SimpleNamespace(state=SimpleNamespace(digest="session"))
    bridge = SimpleNamespace(Offline=ConnectionError, LINKS={})
    private = SimpleNamespace(code="conflict", message="private", extra={"version": "v"})
    with pytest.raises(HTTPException) as exc:
        core.workspace_failed_call(request, 7, ("p", False, False), private, {"conflict": 409}, bridge,
                                   (lambda *_: False, None, pytest.fail, refuse))
    assert exc.value.detail == {"code": "closed", "message": "Сеанс Студии закрыт"}


def test_workspace_archive_owns_directory_order_and_requires_complete_tree(files):
    body = SimpleNamespace(paths=["sub", "last"], directories=["sub"])
    archive = files.archive(body, 3)
    assert archive.request() == ("files", "sub")
    stamp = lambda: 1700000000
    archive.append({"items": [{"name": "a", "dir": False}]}, files, stamp)
    assert archive.request() == ("raw", "sub/a")
    with pytest.raises(ValueError, match="incomplete"):
        archive.finish()
    archive.append({"data": "YWJj"}, files, stamp)
    assert archive.request() == ("raw", "last")
    archive.append({"data": ""}, files, stamp)
    assert archive.request() is None
    with ZipFile(BytesIO(archive.finish())) as result:
        assert result.namelist() == ["sub/", "sub/a", "last"]
        assert result.read("sub/a") == b"abc" and result.testzip() is None


def test_invalid_directory_cannot_partially_expand_or_escape(files):
    archive = files.archive(SimpleNamespace(paths=["sub"], directories=["sub"]), 100)
    with pytest.raises(HTTPException) as exc:
        archive.append({"items": [{"name": "ok", "dir": False}, {"name": "..", "dir": True}]}, files, pytest.fail)
    assert exc.value.status_code == 422 and exc.value.detail["code"] == "path"
    assert archive.request() == ("files", "sub")


def test_preview_does_not_mix_snapshots_or_return_a_partial_codepoint(files):
    raw = "🌐".encode()
    preview = core.WorkspaceText(4, 2)

    def append(block, revision):
        preview.append({"data": b64encode(block).decode(), "snapshot": revision * 64, "size": 4}, files)

    assert preview.request() == {"offset": 0, "expected": None}
    append(raw[:2], "a")
    assert preview.request() == {"offset": 2, "expected": "a" * 64}
    with pytest.raises(HTTPException) as exc:
        append(raw[2:], "b")
    assert exc.value.status_code == 502
    with pytest.raises(ValueError, match="incomplete"):
        preview.finish()
    append(raw[2:], "a")
    assert preview.request() is None and preview.finish() == raw
