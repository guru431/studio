"""Один профиль Android на стороне Studio и в JVM-тестах моста."""
import asyncio
import base64
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import httpx
import pytest

import access
import agent_release
import bridge
import db
import release
import state
import studio_cli
from conftest import signin
from fake_bridge import FakeMachine, connect, drop, enroll, pid, settle
from historical_schema import install_schema
from test_studio_cli import ADMIN, CONFIG, configure

FRAMES = Path(__file__).parent / "android"


def phone(s):
    uid, group = configure(s)
    access.set_members(group, [uid])
    aid, key = enroll(s, name="Phone")
    signin(s, "owner")
    mobile = FakeMachine({"alpha": {"chats": {}}, "beta": {}}, pin="1234")
    mobile.platform = "android"
    mobile.pin_timeout = mobile.passive_requests = True
    link = connect(s, aid, mobile)
    return uid, aid, key, link, f"/api/code/agents/{aid}"


def test_android_upgrade_preserves_keys_grants_and_cascades(env):
    with closing(db.connect(env.db_path)) as conn:
        install_schema(conn, 116)
        conn.executemany("INSERT INTO users(id, login, name, pw_hash, created) VALUES (?, ?, 'name', 'hash', 0)",
                         [(1, "owner"), (2, "member")])
        conn.executemany("INSERT INTO agents(user_id, name, key_hash, platform, created) VALUES(1, 'PC', ?, ?, 1)",
                         [(str(n), p) for n, p in enumerate(("win32", "darwin", "linux", None))])
        conn.execute("INSERT INTO project_members(agent_id, project, user_id, created) VALUES(1, 'p', 2, 0)")
        conn.execute("INSERT INTO code_chats(user_id, agent_id, project, session_id, state, created, updated)"
                     " VALUES(1,1,'p','s','open',0,0)")
        def rows():
            return [conn.execute(f"SELECT * FROM {name} ORDER BY rowid").fetchall()
                    for name in ("agents", "project_members", "code_chats")]
        before = rows()
        db.migrate(conn)
        assert before == rows()
        conn.execute("UPDATE agents SET platform='android' WHERE id=4")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE agents SET platform='other'")
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        conn.execute("DELETE FROM agents WHERE id=1")
        assert rows()[1:] == [[], []]


def test_welcome_pin_and_owner_boundary(studio):
    uid, aid, key, link, root = phone(studio)
    welcome = json.loads((FRAMES / "welcome.json").read_text())
    assert link.sent[0] == welcome | {"studio_version": release.VERSION}
    for bad in ({"has_pin": False}, {"android_v1": 1}, {"studio_runtime": 1}, {"desktop_touch": "yes"},
                {"platform": "linux"}, {"terminal": True}, {"project_sharing": True}, {"studio_install": "available"}):
        with pytest.raises(bridge.ProtocolError):
            bridge.parse_hello(link.machine.hello | bad)
    c = studio.c
    assert c.get(root + "/android/status").status_code == 409
    assert c.post(root + "/open", json={"pin": "1234"}).status_code == 204
    assert c.get(root + "/android/status").json()["battery_percent"] == 72
    assert link.machine.requests[-1]["passive"]
    assert c.get(root + "/android/apps?limit=101").status_code == 422
    assert c.get(root + "/android/apps").json()["partial"]
    action = {"request_id": "f" * 32, "package": "org.example.reader", "action": "launch"}
    assert c.post(root + "/android/apps/action", json=action).status_code == 202
    assert c.post(root + "/android/apps/action", json=action | {"op": "open"}).status_code == 422
    assert c.post(root + "/studio-cli/install").status_code == 409
    assert c.get(root + "/projects").json()["items"][0]["virtual"]
    assert c.get(root + f"/projects/{pid('alpha')}/members").status_code == 409
    assert c.post(root + f"/projects/{pid('alpha')}/chats?engine=claude").status_code == 409
    assert "studio_install" not in c.get("/api/agents").json()["items"][0]
    other, _ = enroll(studio, name="PC")
    assert c.get(f"/api/agents/{aid}/replace?new_id={other}").status_code == 409
    signin(studio, "admin")
    assert c.get(root + "/android/status").status_code == 404
    assert not c.get("/api/agents").json()["items"]
    drop(studio, link)
    signin(studio, "owner")
    row = c.get("/api/agents").json()["items"][0]
    assert row["platform"] == "android" and not row["online"]


def test_phone_project_actions_require_owner_pin_and_capability(studio):
    _, _, _, link, root = phone(studio)
    c = studio.c
    data = {"action": "create", "request_id": "c" * 32}
    path = root + "/android/projects/action"
    assert c.post(path, json=data).status_code == 409
    assert c.post(root + "/open", json={"pin": "1234"}).status_code == 204
    assert c.get("/api/agents").json()["items"][0]["android_projects"]
    assert c.post(path, json=data | {"project": pid("beta")}).status_code == 422
    assert c.post(path, json=data | {"action": "remove"}).status_code == 422
    assert c.post(path, json=data | {"uri": "content://example.org"}).status_code == 422
    assert c.post(path, json=data).status_code == 202
    assert link.machine.requests[-1]["op"] == "android_project_action"
    result = c.get(root + "/android/actions/" + data["request_id"])
    assert result.json()["pid"] == pid("AndroidFolder") and link.machine.requests[-1]["passive"]
    link.hello.pop("android_projects")
    assert c.post(path, json=data).status_code == 409
    signin(studio, "admin")
    assert c.post(path, json=data).status_code == 404


def test_profile_receipt_and_completion(studio):
    _, _, _, link, root = phone(studio)
    c = studio.c
    assert c.post(root + "/open", json={"pin": "1234"}).status_code == 204
    path = root + f"/projects/{pid('alpha')}/chats"
    chat = c.post(path + "?engine=studio").json()["chat"]
    url = f"{path}/{chat}"
    assert c.get(url).json()["items"] == []
    assert c.post(url + "/state", json={"android_mode": "observe"}).status_code == 200
    request = link.machine.requests[-1]
    assert request["android_profile"]["vision_model"] is None
    assert "studio_settings" not in request and CONFIG["api_key"] not in str(request)
    assert not state.DB.execute("SELECT * FROM studio_cli_turns").fetchall()
    assert c.post(url + "/state", json={"access": "bypassPermissions"}).status_code == 422
    assert c.post(url + "/state", json={"android_mode": "system"}).status_code == 200
    assert link.machine.requests[-1]["android_mode"] == "system"
    link.hello.pop("android_system")
    assert c.post(url + "/state", json={"android_mode": "system"}).status_code == 409
    assert c.post(url + "/turn", json={"text": "test"}).status_code == 422
    body = {"text": "test", "android_mode": "observe", "request_id": "a" * 32}
    link.machine.script = [{"k": "text", "text": "OK"}, {"k": "done", "status": "done"}]
    assert "OK" in c.post(url + "/turn", json=body).text
    settle(studio)
    req = link.machine.requests[-1]
    assert len(req["turn_receipt"]) == 64 and req["android_mode"] == "observe"
    assert c.post(url + "/turn", json=body).json()["repeat"] == "turn"
    assert link.machine.turns == 1
    assert {"t": "completion_ack", "turn": req["studio_turn"]} in link.sent
    assert not state.DB.execute("SELECT * FROM studio_cli_turns").fetchall()


def test_gateway_vision_is_opt_in_and_cannot_change_recipient(studio, monkeypatch):
    import studio_cli_api
    with pytest.raises(PermissionError):
        studio_cli_api._payload([base64.b64encode(b'{"messages":[{"content":[{"type":"image"}]}]}')], "agent")
    uid, aid, _, link, _ = phone(studio)
    args = {"project": pid("alpha"), "chat": "a"}
    studio_cli.configure(uid, aid, "turn", args, android=True)
    calls = []

    async def submit(purpose, model):
        def upstream(req):
            calls.append(json.loads(req.content)["model"])
            return httpx.Response(200, json={"type": "message", "content": [{"text": "yes"}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            monkeypatch.setattr(state, "HTTP", client)
            payload = json.dumps({"model": model, "messages": []}).encode()
            bridge.deliver(link, {"t": "studio_api", "id": "b" * 32, "turn": args["studio_turn"], "purpose": purpose,
                                  "path": "/v1/messages", "body": base64.b64encode(payload).decode(), "more": False})
            await asyncio.gather(*(request.task for request in link.studio_api.pending.values()))
            return link.sent[-1]
    def run(purpose, model):
        return studio.c.portal.call(submit, purpose, model)
    assert run("vision", "reader")["status"] == 403
    assert run("agent", "small-test")["status"] == 403
    assert run(None, CONFIG["model"])["status"] == 403
    signin(studio, "admin")
    assert studio.c.put(ADMIN, json=CONFIG | {"vision_model": "reader"}).status_code == 200
    assert "vision_model" not in state.DB.execute("SELECT settings FROM studio_cli").fetchone()[0]
    assert run("vision", "reader")["end"] and run("agent", CONFIG["model"])["end"]
    access.set_members(state.DB.execute("SELECT group_id FROM studio_cli").fetchone()[0], [])
    assert run("vision", "reader")["status"] == 403
    assert calls == ["reader", CONFIG["model"]]


def test_late_completion_does_not_finish_the_next_turn(studio):
    uid, aid, _, link, _ = phone(studio)
    project, chat = pid("alpha"), "11111111-2222-3333-4444-555555555555"
    first = {"project": project, "chat": chat}
    second = first.copy()
    studio_cli.configure(uid, aid, "turn", first, android=True)
    studio_cli.configure(uid, aid, "turn", second, android=True)

    async def deliver():
        queue = bridge.watch(aid, chat, project=project)
        try:
            event = {"t": "ev", "project": project, "chat": chat, "turn": first["studio_turn"],
                     "e": {"k": "done", "status": "stopped"}}
            bridge.deliver(link, event)
            bridge.deliver(link, event)
            assert queue.empty()
            assert [r[0] for r in state.DB.execute("SELECT turn FROM studio_cli_turns")] == [second["studio_turn"]]
            bridge.deliver(link, {**event, "turn": second["studio_turn"]})
            assert queue.qsize() == 1
        finally:
            bridge.unwatch(aid, chat, queue)

    studio.c.portal.call(deliver)
    assert not state.DB.execute("SELECT * FROM studio_cli_turns").fetchall()


def test_android_screen_rejects_mixed_and_unversioned_gestures(studio):
    _, _, _, link, base = phone(studio)
    c = studio.c
    c.post(base + "/open", json={"pin": "1234"})
    link.hello.update(desktop=True, desktop_touch=True)
    link.machine.desktop_enabled = True
    root = base + "/desktop"
    control = c.post(root + "/start", json={}).json()["control"]
    picture = c.post(root + "/frame", json={"control": control, "monitor": 0}).json()
    assert len(picture["frame_id"]) == 32 and picture["orientation"] == 90
    gesture = {"type": "tap", "x": 0.4, "y": 1.0}
    frame = {"control": control, "frame_id": "a" * 32, "orientation": 90, "events": [gesture]}
    for bad in ({"frame_id": None}, {"orientation": 45}, {"events": [gesture, gesture]},
                {"events": [gesture | {"x": 1.1}]}, {"events": [{"type": "key", "code": "KeyA", "down": True}]}):
        assert c.post(root + "/input", json=frame | bad).status_code == 422
    assert c.post(root + "/input", json=frame).status_code == 204
    assert link.machine.requests[-1]["events"] == [gesture]
    link.hello["desktop_touch"] = False
    assert c.post(root + "/input", json=frame).status_code == 409


def test_android_package_needs_matching_manifest_and_device(studio, monkeypatch, tmp_path):
    apk = tmp_path / "studio-agent-android.apk"
    apk.write_bytes(b"synthetic release")
    manifest = {"version": "0.1.0", "version_code": 1, "min_api": 30, "package": "studio.agent.android",
                "size": apk.stat().st_size, "sha256": hashlib.sha256(apk.read_bytes()).hexdigest(),
                "certificate_sha256": "a" * 64, "revision": "f" * 40}
    apk.with_suffix(".json").write_text(json.dumps(manifest))
    monkeypatch.setattr(agent_release, "APK", apk)
    url = "/api/agent/download?platform=android"
    update = "/api/agent/package?platform=android"
    c = studio.c
    assert c.get(url).status_code == 401
    _, _, key, link, _ = phone(studio)
    assert link.sent[0]["android_release"] == c.get("/api/agents").json()["android_release"] == manifest
    assert c.get("/api/agent/android-release").json() == {"android_release": manifest}
    assert c.get(url).content == apk.read_bytes()
    assert c.get(update).status_code == 401
    assert c.get(update, headers={"Authorization": "Bearer " + key}).content == apk.read_bytes()
    studio.c.portal.call(bridge._studio_check, link, "refresh", False)
    assert link.sent[-1]["id"] == "refresh" and link.sent[-1]["android_release"] == manifest
    apk.write_bytes(b"corrupt")
    studio.c.portal.call(bridge._studio_check, link, "withdrawn", False)
    assert link.sent[-1]["id"] == "withdrawn" and link.sent[-1]["android_release"] is None
    assert c.get(url).status_code == 404


def test_admin_checks_do_not_confuse_text_tools_and_vision(studio, monkeypatch):
    configure(studio)
    calls = []

    async def probe(*args, json, **kwargs):
        calls.append(json["model"])
        if "tools" in json:
            block = {"type": "tool_use", "name": "check", "input": {}, "id": "test"}
        else:
            block = {"type": "text", "text": "OK"}
        return httpx.Response(200, json={"type": "message", "content": [block]})

    import upstream
    monkeypatch.setattr(upstream, "request", probe)
    path = ADMIN + "/checks"
    assert studio.c.post(path + "/vision").status_code == 409 and not calls
    assert studio.c.put(ADMIN, json=CONFIG | {"vision_model": "reader"}).is_success
    for kind in ("text", "tools", "vision"):
        assert studio.c.post(path + "/" + kind).is_success
    assert calls == [CONFIG["model"], CONFIG["model"], "reader"]
    result = studio.c.get(path).json()
    assert result["text"]["ok"] and result["tools"]["ok"] and not result["vision"]["ok"]
    assert all(set(entry) == {"ok", "checked"} for entry in result.values())
    signin(studio, "owner")
    assert studio.c.post(path + "/text").status_code == 403 and len(calls) == 3
