"""Совместимость файлов, контекста запроса и каналов сервера с API 20."""
import asyncio
import gc
import mimetypes
import os
import weakref
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import admin
import auth
import bridge
import clock
import images
import lock_policy
import operations
import state
from conftest import T0
from studio_native import core, execute


def test_release_result_is_private_to_the_chat_operation(monkeypatch):
    async def release(conn):
        return False

    async def cancelled(conn):
        raise asyncio.CancelledError

    monkeypatch.setattr(clock, "NOW", lambda: T0)
    task = core.ChatTask(7, "chat", "message", None, "model", [])
    monkeypatch.setattr(images, "free_models", release)
    assert asyncio.run(execute(core.chat_free_images(task))) is False
    assert asyncio.run(task._free_images()) is None
    monkeypatch.setattr(images, "free_models", cancelled)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(task._free_images())


def test_snapshot_matches_path_order_and_file_bytes(tmp_path):
    root = tmp_path / "static"
    for path in ("dir/a.js", "dir-b", "Dir03/test.mjs", "a.txt", "я/😀.bin"):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.encode() + b"\x00\r\n")
    files = sorted(p for p in root.rglob("*") if p.is_file())
    entries = [(p.relative_to(root).as_posix(), p.read_bytes()) for p in files]
    version, assets = core.static_directory(root, mimetypes.guess_type)
    assert (version, assets) == core.static_snapshot(entries, mimetypes.guess_type)
    assert list(assets) == [name for name, _ in entries]
    (root / "dir/a.js").write_bytes(b"changed")
    assert assets["dir/a.js"][0] == b"dir/a.js\x00\r\n"


def test_snapshot_omits_links_outside_static(tmp_path):
    root = tmp_path / "static"
    root.mkdir()
    other = tmp_path / "outside"
    other.mkdir()
    (other / "hidden").write_bytes(b"hidden")
    (root / "entry").write_bytes(b"public")
    expected = {"entry"}
    if os.name == "nt":
        # Для точки соединения каталогов не нужны права на создание symlink.
        import _winapi
        _winapi.CreateJunction(str(other), str(root / "outside"))
    else:
        (root / "outside").symlink_to(other / "hidden")
        (root / "inside").symlink_to(root / "entry")
        (root / "loop").symlink_to(root, target_is_directory=True)
        expected.add("inside")
    _, assets = core.static_directory(root, mimetypes.guess_type)
    assert set(assets) == expected
    assert all(record[0] == b"public" for record in assets.values())


def test_request_cancellation_restores_outer_permissions_and_epoch(monkeypatch):
    monkeypatch.setattr(lock_policy, "hidden", lambda digest: {"code", digest})
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=71), digest="ocr"))

    async def run():
        in_request = asyncio.Event()
        outer = operations.snapshot(15)
        with operations.restore(outer):
            async def handler(req):
                assert req is request
                assert lock_policy.RESTRICTED_UID.get() == 71
                assert lock_policy.RESTRICTED.get() == {"code", "ocr"}
                assert operations._CURRENT.get()[0].user_id == 71
                in_request.set()
                await asyncio.Future()

            async def middleware():
                with pytest.raises(asyncio.CancelledError):
                    await auth._in_session(request, handler)
                assert operations._CURRENT.get() is outer
                assert lock_policy.RESTRICTED_UID.get() is None
                assert not lock_policy.RESTRICTED.get()

            task = asyncio.create_task(middleware())
            await asyncio.wait_for(in_request.wait(), 5)
            task.cancel()
            await task

    asyncio.run(run())


def test_body_rechecked_only_after_complete_read(monkeypatch):
    events = []

    async def read():
        yield b"123"
        yield b"45"
        events.append("read")

    def denied(request):
        events.append("recheck")
        raise HTTPException(401)

    monkeypatch.setattr(auth, "recheck", denied)
    request = SimpleNamespace(stream=read)
    assert asyncio.run(auth.small_body(request, 4)) is None
    assert not events
    with pytest.raises(HTTPException) as error:
        asyncio.run(auth.small_body(request, 5))
    assert error.value.status_code == 401
    assert events == ["read", "recheck"]


def test_smtp_confirmation_rejects_concurrent_edit(monkeypatch):
    original = {"host": "first.example.test"}
    changes = []
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=73), digest="test"))
    body = SimpleNamespace(admin_password="test")

    async def confirm(*args, **kwargs):
        changes.append("confirm")
        monkeypatch.setattr(admin.account_mail, "settings", lambda: {"host": "changed.example.test"})

    monkeypatch.setattr(admin.account_mail, "settings", lambda: original)
    monkeypatch.setattr(admin.account_mail, "prepare_settings", lambda body: {"host": "second.example.test"})
    monkeypatch.setattr(admin.account_mail, "destination", lambda settings: settings["host"])
    monkeypatch.setattr(admin.account_mail, "save_settings", lambda *args: pytest.fail("lost concurrent edit"))
    monkeypatch.setattr(auth, "confirm_password", confirm)
    monkeypatch.setattr(auth, "recheck", lambda request: changes.append("recheck"))
    monkeypatch.setattr(auth, "require_admin", lambda request: changes.append("admin"))
    with pytest.raises(HTTPException) as error:
        asyncio.run(admin.save_smtp_settings(body, request))
    assert error.value.status_code == 409 and error.value.detail["code"] == "smtp_changed"
    assert changes == ["confirm", "recheck", "admin"]


def test_retired_http_client_closes_on_cancellation(monkeypatch):
    async def run():
        started = asyncio.Event()
        closed = []

        async def hold(seconds):
            started.set()
            await asyncio.Future()

        async def close():
            closed.append(True)

        monkeypatch.setattr(clock, "SLEEP", hold)
        task = asyncio.create_task(state._retire(SimpleNamespace(aclose=close)))
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert closed == [True]

    asyncio.run(run())


def test_link_and_cli_relay_are_released_together():
    link = bridge.Link(13, 7, "test")
    assert isinstance(link.studio_api, core.CliRelay)
    ref = weakref.ref(link)
    del link
    gc.collect()
    assert ref() is None
