"""Проверки повторного доступа при смене роли, зеркала и модели."""
from base64 import b64encode
from contextlib import closing
import logging
import sqlite3
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

import db
from studio_native import core


def refuse(status, code, message):
    return HTTPException(status, {"code": code, "message": message})


@pytest.fixture
def database(schema_db):
    with closing(db.connect(":memory:")) as conn:
        conn.deserialize(schema_db)
        conn.executemany("INSERT INTO users(id,login,name,pw_hash,created) VALUES(?,?,?,'hash',0)",
                         [(7, "owner", "Owner"), (8, "member", "Member")])
        conn.execute("INSERT INTO agents(id,user_id,name,key_hash,created) VALUES(5,7,'device','hash',0)")
        conn.execute("INSERT INTO project_members(agent_id,project,user_id,role,created) "
                     "VALUES(5,'p',8,'viewer',1)")
        yield conn


def test_regranted_membership_does_not_inherit_pending_promotion(database):
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=7)))
    checks = lambda *_: {}, lambda _: None, lambda: None, HTTPException
    change = core.WorkspaceRoleChange(database, request, (5, "p", 8), "editor", checks)
    assert change.confirm
    database.execute("UPDATE project_members SET created = 2")
    with pytest.raises(HTTPException) as exc:
        change.apply(database, request, (lambda: None, HTTPException, pytest.fail, None))
    assert exc.value.status_code == 404
    assert database.execute("SELECT role FROM project_members").fetchone()[0] == "viewer"


def test_failed_revocation_keeps_access_and_does_not_wake_watchers(database):
    database.execute("CREATE TRIGGER broken AFTER DELETE ON project_members BEGIN SELECT RAISE(FAIL,'keep'); END")
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=7)))
    callbacks = lambda *_: {}, pytest.fail, pytest.fail, logging.getLogger("studio")
    with pytest.raises(sqlite3.IntegrityError, match="keep"):
        core.workspace_withdraw(database, request, (5, "p", 8), callbacks)
    assert not database.in_transaction
    assert database.execute("SELECT count(*) FROM project_members").fetchone()[0] == 1


def test_mirror_destination_must_still_match_folder_and_project():
    checks = core.WorkspaceMirrors(refuse, pytest.fail, ValueError, HTTPException,
                                   ("changed", "busy", "project", "destination", "key"))
    identity = {"folder": "copy"}
    peer = {"folder": "copy", "pid": "a" * 16, "exists": True}
    assert checks.folder(peer, peer["pid"], identity, True) == "copy"
    with pytest.raises(HTTPException) as exc:
        checks.folder(peer, "b" * 16, identity, True)
    assert exc.value.status_code == 409
    peer["exists"] = False
    with pytest.raises(HTTPException) as exc:
        checks.folder(peer, peer["pid"], identity, True)
    assert exc.value.status_code == 404


def test_cli_rechecks_destination_after_receiving_all_parts():
    initial = SimpleNamespace(api_url="https://first.example", model="v")
    changed = SimpleNamespace(api_url="https://second.example", model="v")
    path = "/v1/messages"
    first = {"path": path, "turn": "a" * 32, "purpose": "vision"}
    exchange = core.CliExchange(None, first, (path,), lambda *_: (initial, None))
    assert not exchange.append(b64encode(b'{"model":"v",'), False)
    assert exchange.append(b64encode(b'"messages":[]}'), True)
    body = exchange.decode(100, 100)
    assert body == {"model": "v", "messages": []}
    with pytest.raises(PermissionError):
        exchange.prepare(None, body, lambda *_: (changed, None))
    with pytest.raises(ValueError, match="closed"):
        exchange.decode(100, 100)


def test_failed_fork_yields_quota_back_to_new_session():
    records = {}
    args = (5, "project", "original"), "codex", (records, 1, "too many"), lambda: 10, refuse
    held = core.WorkspaceFork(*args)
    with pytest.raises(HTTPException) as exc:
        core.WorkspaceFork(*args)
    assert exc.value.status_code == 429
    held.release()
    renewed = core.WorkspaceFork(*args)
    assert renewed.reply("new", {"draft": "🧭abcd"}, 2) == {"chat": "new", "engine": "codex", "draft": "🧭a"}


def test_foreign_request_cannot_detach_an_enrolled_device(database):
    def rejected(ip, status, code, message, action):
        assert action == "отвязка"
        return refuse(status, code, message)

    devices = core.WorkspaceDevices(HTTPException, rejected, logging.getLogger("studio"), "foreign")
    auth = SimpleNamespace(client_ip=lambda _: "test", foreign_origin=lambda _: True)
    request = SimpleNamespace(headers={"authorization": "Bearer device"})
    with pytest.raises(HTTPException) as exc:
        devices.unenroll(database, request, auth, lambda _: "hash", pytest.fail)
    assert exc.value.status_code == 403
    assert database.execute("SELECT id FROM agents").fetchone()[0] == 5


def test_remote_member_never_sends_pin_or_requests_permission_change():
    remote = core.WorkspaceRemote(refuse, "odd")
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=8)))
    assert remote.open(request, {"user_id": 7, "has_pin": True}, "pin") == ("projects", {}, None)
    assert remote.phone_status("android_project_action", {"waiting": True}) == 202
    assert remote.phone_status("android_project_action", {"waiting": 1}) == 200
    assert remote.phone_status("android_status", {"waiting": True}) == 200


def test_pdf_cache_publication_rechecks_session_and_never_crosses_devices():
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=7), digest="a"))
    cache = {}
    preview = core.WorkspacePage(request, 5, "p", "notes.pdf", cache, 10)

    def closed(*_):
        raise HTTPException(409)

    with pytest.raises(HTTPException):
        preview.publish(request, cache, b"document", 2, closed)
    assert cache == {}
    assert preview.publish(request, cache, b"document", 2, lambda *_: None) == {"X-Studio-Pages": "2"}
    assert core.WorkspacePage(request, 5, "p", "notes.pdf", cache, 11).cached() == (b"document", 2)
    assert core.WorkspacePage(request, 6, "p", "notes.pdf", cache, 11).cached() is None
    request.state.digest = "b"
    assert core.WorkspacePage(request, 5, "p", "notes.pdf", cache, 11).cached() is None


def test_changed_project_choice_interrupts_download_and_prevents_charging():
    row = {"id": "link", "audience": "public"}
    pick = lambda *_: ("folder/file", "file")
    transfer = core.ProjectDownload(None, row, "item", None, "cookie", (pytest.fail, pick, pytest.fail))
    assert transfer.filename == "file"
    callbacks = lambda *_, **kw: row, lambda *_: ("folder/file", "another")
    assert not transfer.available(None, None, callbacks, HTTPException)
    with pytest.raises(HTTPException) as exc:
        transfer.deliver(None, None, SimpleNamespace(status_code=200), callbacks, lambda: HTTPException(404), {})
    assert exc.value.status_code == 404
