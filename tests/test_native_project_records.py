"""Согласованность вкладок, прав, отметок чата и выбора канала между Rust и эталоном."""
from collections import deque
from contextlib import closing, contextmanager
import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest

import code_chats
import db
import project_access
import studio_cli
from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


@contextmanager
def _project(schema):
    with closing(db.connect(":memory:")) as conn:
        conn.deserialize(schema)
        conn.executemany("INSERT INTO users(id,login,name,pw_hash,created) VALUES(?,?,?,'hash',0)",
                         [(1, "alpha", "A"), (2, "beta", "B")])
        conn.executemany("INSERT INTO agents(id,user_id,name,key_hash,created,platform) VALUES(?,1,?,?,0,?)",
                         [(1, "one", "a", "linux"), (2, "two", "b", "android"), (3, "three", "c", "linux")])
        conn.execute("INSERT INTO project_members(agent_id,project,user_id,created,expires) VALUES(1,'p',2,10,40)")
        yield conn


def _exercise(module, schema):
    with _project(schema) as conn:
        def view(uid):
            return module.workspace_load(conn, uid, lambda aid, pid=None: aid == 1)

        conn.execute("BEGIN IMMEDIATE")
        for uid in (1, 2):
            for i, chat in enumerate(("a", "b", "c")):
                body = SimpleNamespace(op="open", aid=1, pid="p", chat=chat)
                module.workspace_change(conn, uid, body, uid == 2, i, 2, 10)
        before = view(2)
        assert before == view(1) and before["projects"][0]["tabs"] == ["b", "c"]
        module.workspace_forget_chat(conn, 1, "p", "c")
        assert view(1)["projects"][0]["active"] == "b"
        assert module.project_expire_grants(conn, 39) == []
        assert module.project_expire_grants(conn, 40) == [(1, "p", 2)]
        assert not view(2)["projects"] and view(1)["projects"]
        conn.rollback()
        assert len(module.agent_inventory(conn, 2, True)) == 1
        conn.executemany("INSERT INTO code_attention(agent_id,project,chat,revision,finished) VALUES(1,?,?,?,?)",
                         [("p", "a", "first", 9), ("p", "b", "second", 10), ("q", "c", "third", 12)])
        rows, hidden = module.agent_activity_scope(conn, 1, 2, ["p"], False)
        assert [r["chat"] for r in rows] == ["b"] and not hidden
        module.agent_mark_read(conn, 1, "p", 2, [("b", "old"), ("c", "third")])
        assert len(module.agent_unread(conn, 1, 2, None)) == 3
        module.agent_mark_read(conn, 1, "p", 2, [("b", "second")])
        assert len(module.agent_unread(conn, 1, 1, None)) == 3
        remaining = [tuple(row) for row in module.agent_unread(conn, 1, 2, None)]
        assert len(remaining) == 2
        owner, grants = module.project_leave_grants(conn, 1, 2)
        assert owner["user_id"] == 1 and grants == [(1, "p", 2)] and not module.agent_inventory(conn, 2, False)
        return before, remaining


def test_project_access_transaction_and_activity(schema_db):
    assert _exercise(core, schema_db) == _exercise(reference, schema_db)


def test_replace_rechecks_both_rows_and_preserves_caller_transaction(schema_db):
    for module in (reference, core):
        with _project(schema_db) as conn:
            for uid, new_id, status in [(1, 1, 422), (2, 3, 404), (1, 2, 409)]:
                with pytest.raises(ValueError) as issue:
                    module.agent_replace_device(conn, uid, 1, new_id, True)
                assert issue.value.args[0] == status
            conn.execute("BEGIN IMMEDIATE")
            module.agent_replace_device(conn, 1, 1, 3, True)
            assert conn.execute("SELECT id FROM agents WHERE key_hash='c'").fetchone()[0] == 1
            conn.rollback()
            assert conn.execute("SELECT id FROM agents WHERE key_hash='c'").fetchone()[0] == 3


def test_missing_device_and_replaced_channel_do_not_touch_record(schema_db):
    for module in (reference, core):
        with _project(schema_db) as conn:
            hello = {"has_pin": True, "cc_version": "1", "projects_root": "example", "platform": "linux"}
            link = SimpleNamespace(hello=hello, agent_id=2, key_hash="b")
            assert module.bridge_hello_record(conn, link, None) == ("protocol", None)
            link.agent_id = 1
            assert module.bridge_hello_record(conn, link, lambda: 10)[0] == "moved"
            link.key_hash = "a"
            assert module.bridge_hello_record(conn, link, lambda: 11)[0] == "online"
            assert not module.bridge_remove_link(conn, {1: object()}, link, {}, None)
            assert conn.execute("SELECT last_seen FROM agents WHERE id=1").fetchone()[0] == 11
            conn.execute("UPDATE users SET disabled=1 WHERE id=1")
            assert module.bridge_hello_record(conn, link, lambda: 12) == ("disabled", None)
            link.key_hash = "unknown"
            assert module.bridge_hello_record(conn, link, lambda: 13) == ("revoked", None)


def test_recovery_is_validated_as_a_batch_before_delivery():
    def replay(module):
        link = SimpleNamespace(hello={}, agent_id=1)
        item = {"project": "0"*16, "chat": "0f8e2a52-5d0e-4b8e-9a51-2f3c4d5e6f70", "status": "done", "ago": 99}
        calls = []

        def capture(*args, **kwargs):
            calls.append((args, kwargs))

        args = {}, ({}, {"done": {}}), (None, capture, capture, capture), lambda: 100, (10, 50)
        assert not module.bridge_recover_batch(link, [item, dict(item, ago=-1)], *args)
        assert not calls
        assert module.bridge_recover_batch(link, [item], *args)
        assert calls[0][0][-1] == 50 and calls[-1][1] == {"recovered": True}
        return calls

    assert replay(core) == replay(reference)


def test_cli_settings_are_linked_to_the_gateway_and_both_accounts(schema_db):
    for module in (reference, core):
        with _project(schema_db) as conn:
            config = studio_cli.AdminConfig(enabled=True, api_url="https://example.test")
            key = db.STUDIO_CLI_GROUP_KEY
            assert module.cli_save_profile(conn, config, b"encrypted", key)
            assert module.cli_save_profile(conn, config, None, key)
            config.api_url = "https://other.example.test"
            assert not module.cli_save_profile(conn, config, None, key)
            conn.execute("UPDATE users SET is_admin=1 WHERE id=1")
            assert module.cli_access(conn, 1, 1, key)
            assert not module.cli_access(conn, 1, 2, key)
            conn.execute("UPDATE users SET is_admin=1 WHERE id=2")
            assert module.cli_access(conn, 1, 2, key)
            conn.execute("UPDATE users SET disabled=1 WHERE id=1")
            assert not module.cli_access(conn, 2, 1, key)


def test_android_release_rejects_replaced_file_and_oversized_manifest(tmp_path):
    data = b"x" * ((256 << 10) + 1)
    path = tmp_path / "demo.apk"
    manifest = path.with_suffix(".json")
    release = {"version": "0.1.0", "version_code": 1, "min_api": 30, "package": "studio.agent.android",
               "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
               "certificate_sha256": "a" * 64, "revision": "f" * 40}
    for module in (reference, core):
        path.write_bytes(data)
        manifest.write_text(json.dumps(release), encoding="utf-8")
        assert module.agent_apk_release(path, manifest, len(data)) == release
        path.write_bytes(data + b"x")
        assert module.agent_apk_release(path, manifest, len(data)) is None
        path.write_bytes(data)
        manifest.write_text(json.dumps(release) + " " * 2048, encoding="utf-8")
        assert module.agent_apk_release(path, manifest, len(data)) is None


def test_private_file_checks_each_ancestor_and_not_siblings():
    for module in (reference, core):
        with closing(db.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE chat_project_files(id,parent_id,name,media_id,user_id,project_id,expires_at)")
            conn.executemany("INSERT INTO chat_project_files(id,parent_id,name,media_id,user_id,project_id,expires_at)"
                             " VALUES(?,?,?,?,?,7,?)", [("r", None, "root", None, 1, None),
                                                      ("dir", "r", "docs", None, 1, 10),
                                                      ("leaf", "dir", "test.txt", 9, 1, None),
                                                      ("unrelated", "dir", "other.txt", 8, 2, None)])
            row = {"user_id": 1, "project_id": 7, "item_id": "r"}
            args = conn, row, "leaf"
            checks = (lambda uid, mid: False), (lambda uid, owner, mid: mid == 9), 10
            assert module.project_link_choice(*args, lambda: 9, *checks) == ("docs/test.txt", 9)
            with pytest.raises(ValueError):
                module.project_link_choice(*args, lambda: 10, *checks)
            conn.execute("UPDATE chat_project_files SET user_id=2 WHERE id='r'")
            with pytest.raises(ValueError):
                module.project_link_choice(*args, lambda: 9, *checks)


def test_bridge_access_distinguishes_active_devices_from_revocation(schema_db):
    for module in (reference, core):
        with _project(schema_db) as conn:
            assert module.bridge_device(conn, "Bearer ", "remove", None) is None
            assert module.bridge_device(conn, "Bearer " + "x" * 257, "active", None) is None
            assert module.bridge_device(conn, "Bearer a", "active", str)["id"] == 1
            conn.execute("UPDATE users SET disabled=1 WHERE id=1")
            assert module.bridge_device(conn, "Bearer a", "active", str) is None
            assert module.bridge_device(conn, "Bearer a", "link", str)["id"] == 1
            assert module.bridge_device(conn, "Bearer a", "remove", str)["id"] == 1
            assert module.bridge_device(conn, "Bearer a", "link", str) is None


def test_first_event_rechecks_access_before_replaying_unsent_items():
    def run(module):
        checks = []

        def closed(digest, access, *, studio):
            checks.append((access, studio))
            return False

        first = ("unsent", {"unsent": [{"text": "private"}]})
        line, stop = module.bridge_first_event(first, "session", None, False, closed)
        assert stop and "closed" in line and "private" not in line
        assert module.bridge_idle_events([], "session", (1, "p"), True, closed) == [line]
        assert checks == [(None, False), ((1, "p"), True)]
        return line, module.bridge_first_event(("turn", {"turn": "a"}), "session", None, False, None)

    assert run(core) == run(reference)


def test_turn_attachments_and_queue_use_only_selected_fields():
    file = code_chats.TurnAttachment(name="report.txt", mime="text/plain", data="YWJj")
    link = SimpleNamespace(hello={"unsent_recovery": True})
    ack = code_chats.UnsentAck(items=["a" * 16], versions={"a" * 16: 2})
    for module in (reference, core):
        assert module.agent_turn_files([], [file], 3, 3) == ([], [file.model_dump()])
        with pytest.raises(OverflowError):
            module.agent_turn_files([], [file], 3, 2)
        assert module.agent_ack_options(None, ack) is None
        assert module.agent_ack_options(link, ack) == {"items": ack.items, "versions": ack.versions, "passive": True}
        assert module.agent_resume({"running": 1}, 2) == (False, [])
        assert module.agent_resume({"running": True}, 2) == (True, None)


def test_agent_chat_quota_changes_only_after_insert(schema_db):
    for module in (reference, core):
        with _project(schema_db) as conn:
            scope = 1, 1, "p", "chat", "claude"
            recent = deque([3])
            assert module.agent_create_chat(conn, scope, recent, 70, 2)
            with pytest.raises(sqlite3.IntegrityError):
                module.agent_create_chat(conn, scope, recent, 71, 2)
            assert list(recent) == [70]
            assert not module.agent_create_chat(conn, scope, recent, 72, 1)


def test_member_scope_and_role_update_are_bound_to_the_same_grant(schema_db):
    for module in (reference, core):
        with _project(schema_db) as conn:
            def now():
                return 10

            body = SimpleNamespace(login="  BeTa ", role="viewer", term="day")
            assign = (conn, 1, 1, "q", body, project_access.TERMS, (now, lambda: None))
            assert module.member_assign(*assign) == (2, True)
            assert module.member_assign(*assign) == (2, False)

            def projects(uid, aid):
                return module.member_projects(conn, uid, aid, project_access.LIVE, now())

            def role(uid, aid, pid):
                return module.member_project_role(conn, uid, aid, pid, project_access.LIVE, now)

            access = SimpleNamespace(projects=projects, role=role, READ_OPS=project_access.READ_OPS)
            agent = module.member_agent(conn, 2, 1, "q", False, projects)
            assert agent is not None and role(2, 1, "q") == "viewer"
            args = {}
            assert set(module.member_request_scope(args, agent, 2, "q", "files", access)) == {"p", "q"}
            assert args == {"shared_projects": ["q"], "shared_readonly": True}
            with pytest.raises(ValueError, match="viewer"):
                module.member_request_scope({}, agent, 2, "q", "turn", access)
            confirm, update = module.member_role_change(conn, 1, "q", 2, "editor")
            assert confirm
            conn.execute("UPDATE project_members SET created = 11 WHERE project='q'")
            assert conn.execute(*update).rowcount == 0
            assert role(2, 1, "q") == "viewer"
