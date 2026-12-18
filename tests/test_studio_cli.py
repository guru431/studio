"""Права, настройки и канал модели Studio CLI с изолированной тестовой Студией."""
import asyncio
import base64
import json
from contextlib import closing

import httpx
import pytest

import access
import bridge
import code_transport
import db
import state
import studio_cli
import studio_cli_api
from conftest import make_user, signin
from fake_bridge import connect, enroll, pid, settle
from historical_schema import install_schema
from test_code import machine

ADMIN = "/api/admin/studio-cli"
CONFIG = {"enabled": True, "api_url": "http://192.0.2.50:4000", "api_key": "test-key-not-a-secret",
          "model": "qwen-flash-next", "aliases": {"small": "small-test"}}


def test_migration_copies_only_members_of_the_selected_group(env, monkeypatch):
    with closing(db.connect(env.db_path)) as conn:
        install_schema(conn, 112)
        conn.executemany("INSERT INTO users(id, login, name, pw_hash, created) VALUES (?, ?, ?, 'hash', 0)",
                         [(1, "member", "Member"), (2, "unrelated", "Unrelated")])
        monkeypatch.setattr(state, "DB", conn)
        selected = access.create_group("Existing access")["id"]
        unrelated = access.create_group("Studio CLI")["id"]
        conn.executemany("INSERT INTO access_group_members(group_id, user_id) VALUES (?, ?)",
                         [(selected, 1), (unrelated, 2)])
        settings = json.dumps({"api_url": CONFIG["api_url"]})
        conn.execute("INSERT INTO studio_cli VALUES (1, 1, ?, ?, ?)", (selected, settings, b"encrypted-key"))

        db.migrate(conn)
        group = next(group for group in access.groups() if group.get("fixed"))
        gid = group["id"]
        assert gid not in (selected, unrelated) and group["name"] == "Studio CLI (2)" and group["members"] == [1]
        assert studio_cli.allowed(1) and not studio_cli.allowed(2)
        assert access.user_groups(1) == [selected, gid] and access.user_groups(2) == [unrelated]
        assert conn.execute("SELECT enabled, settings, token_enc FROM studio_cli").fetchone()[:] == (1, settings, b"encrypted-key")
        assert conn.execute("SELECT group_id FROM studio_cli").fetchone()[0] == gid  # прежний сервер
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def configure(s):
    make_user(s, "admin", is_admin=True)
    uid = make_user(s, "owner")
    signin(s, "admin")
    group = next(item for item in s.c.get("/api/admin/groups").json()["items"] if item["name"] == "Studio CLI")
    assert group["fixed"] and group["members"] == []
    state.DB.execute("UPDATE settings SET value=? WHERE key='allowlist'", (json.dumps(["192.0.2.50:4000"]),))
    result = s.c.put(ADMIN, json=CONFIG)
    assert result.status_code == 200, result.text
    return uid, group["id"]


def test_admin_settings_are_structured_and_key_is_bound_to_gateway(studio):
    _, group = configure(studio)
    c = studio.c
    saved = c.get(ADMIN).json()
    assert saved.pop("token_set") and "api_key" not in saved and "group_id" not in saved
    assert CONFIG["api_key"] not in str(tuple(state.DB.execute("SELECT * FROM studio_cli").fetchone()))
    assert c.put(ADMIN, json={**saved, "context": 1}).status_code == 422
    assert c.put(ADMIN, json={**saved, "hooks": {"start": "unused"}}).status_code == 422
    assert c.put(ADMIN, json={**saved, "group_id": group}).status_code == 422
    assert c.put(ADMIN, json={**saved, "effort": "low", "timeout_ms": 4000}).json()["token_set"]
    admin = state.DB.execute("SELECT id FROM users WHERE login='admin'").fetchone()[0]
    assert access.user_groups(admin) == [] and studio_cli.allowed(admin)
    path = f"/api/admin/groups/{group}"
    assert c.patch(path, json={"name": "New name"}).status_code == c.delete(path).status_code == 409
    state.DB.execute("UPDATE settings SET value=? WHERE key='allowlist'", (json.dumps(["192.0.2.51:4000"]),))
    assert c.put(ADMIN, json={**saved, "api_url": "http://192.0.2.51:4000"}).status_code == 422
    signin(studio, "owner")
    assert c.get(ADMIN).status_code == c.put(ADMIN, json=CONFIG).status_code == 403


def test_install_and_chat_require_group_in_addition_to_open_computer(studio):
    uid, group = configure(studio)
    c = studio.c
    aid, _ = enroll(studio)
    signin(studio, "owner")
    m = machine()
    m.studio_install = "available"
    m.claude_installed = False
    link = connect(studio, aid, m)
    root = f"/api/code/agents/{aid}"
    install = root + "/studio-cli/install"
    chats = root + f"/projects/{pid('alpha')}/chats"
    assert link.sent[0]["studio_info"] is None
    assert "studio_install" not in c.get("/api/agents").json()["items"][0]
    assert c.post(install).status_code == c.post(chats + "?engine=studio").status_code == 403
    other_group = access.create_group("Other group")["id"]
    access.set_members(other_group, [uid])
    assert c.post(install).status_code == 403
    path = f"/api/admin/groups/{group}/members"
    signin(studio, "admin")
    assert c.put(path, json={"user_ids": [uid]}).json()["members"] == [uid]
    signin(studio, "owner")
    assert c.get("/api/agents").json()["items"][0]["studio_install"] == "available"
    assert c.post(chats + "?engine=studio").status_code == 409
    assert c.post(install).status_code != 200
    assert c.post(root + "/open", json={"pin": None}).status_code == 204
    assert c.post(install).json() == {"state": "installing"}
    studio.c.portal.call(bridge.deliver, link, {"t": "studio_status", "state": "ready"})
    catalog = c.get("/api/agents").json()["items"][0]["studio"]
    assert catalog["defaults"]["model"] == CONFIG["model"]
    chat = c.post(chats + "?engine=studio").json()["chat"]
    url = f"{chats}/{chat}"
    assert c.post(url + "/state", json={"model": "unauthorized"}).status_code == 422
    assert c.post(url + "/state", json={}).status_code == 200
    frame = m.requests[-1]
    assert frame["engine"] == "studio"
    env = frame["studio_settings"]["env"]
    assert env["ANTHROPIC_SMALL_FAST_MODEL"] == "small-test"
    assert env["ANTHROPIC_DEFAULT_FABLE_MODEL"] == env["ANTHROPIC_DEFAULT_OPUS_MODEL"] == CONFIG["model"]
    assert env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "1048576"
    assert env["API_TIMEOUT_MS"] == "3000000"
    assert CONFIG["api_key"] not in str(link.sent) and CONFIG["api_url"] not in str(link.sent)
    m.script = [{"k": "text", "text": "OK"}, {"k": "done", "status": "done"}]
    assert "OK" in c.post(url + "/turn", json={"text": "test"}).text
    assert not state.DB.execute("SELECT * FROM studio_cli_turns").fetchall()
    assert chat in c.get(chats).text
    signin(studio, "admin")
    assert c.put(path, json={"user_ids": []}).json()["members"] == []
    signin(studio, "owner")
    assert c.post(url + "/state", json={}).status_code == c.get(url).status_code == 403
    assert chat not in c.get(chats).text
    assert "studio" not in c.get("/api/agents").json()["items"][0]
    assert c.post(url + "/turn", json={"text": "test"}).status_code == 403


def test_ws_messages_proxy_enforces_turn_owner_model_and_revocation(studio, monkeypatch):
    uid, group = configure(studio)
    access.set_members(group, [uid])
    aid, _ = enroll(studio)
    m = machine()
    m.studio_install = "ready"
    link = connect(studio, aid, m)
    calls = []

    def upstream(req):
        calls.append(req)
        if json.loads(req.content).get("stream"):
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=b"data: ok\n\n")
        if len(calls) == 2:
            return httpx.Response(401, text=CONFIG["api_key"])
        return httpx.Response(200, json={"type": "message", "content": [{"text": "yes"}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            monkeypatch.setattr(state, "HTTP", client)
            args = {"project": pid("alpha"), "chat": "a"}
            studio_cli.configure(uid, aid, "turn", args)
            frame = {"t": "studio_api", "id": "b" * 32, "turn": args["studio_turn"], "path": "/v1/messages",
                     "body": base64.b64encode(b'{"model":"other","messages":[],"stream":true}').decode()}

            async def submit(payload):
                bridge.deliver(link, payload)
                await asyncio.gather(*(request.task for request in link.studio_api.pending.values()))
                return link.sent[-1]

            assert (await submit({**frame, "path": "/v1/other"}))["status"] == 400
            assert (await submit({**frame, "beta": "unsupported/format"}))["status"] == 400
            assert (await submit({**frame, "turn": "a" * 32}))["status"] == 403
            assert (await submit(frame))["end"]
            assert base64.b64decode(link.sent[-2]["data"]) == b"data: ok\n\n"
            assert len(calls) == 1
            assert str(calls[0].url) == CONFIG["api_url"] + "/v1/messages"
            assert calls[0].headers["Authorization"] == "Bearer " + CONFIG["api_key"]
            assert json.loads(calls[0].content)["model"] == CONFIG["model"]
            bridge.deliver(link, {"t": "studio_check", "id": "test", "probe": True})
            await asyncio.gather(*bridge.TASKS)
            assert link.sent[-1]["info"] == {"warning": "auth"}
            assert link.studio_verified is None
            studio.clock[0] += 31
            bridge.deliver(link, {"t": "studio_check", "id": "retry", "probe": True})
            await asyncio.gather(*bridge.TASKS)
            assert link.sent[-1]["info"] == {"model": CONFIG["model"], "context": 1048576}
            assert link.studio_warning is None
            assert json.loads(calls[-1].content)["max_tokens"] == 1
            token = state.DB.execute("SELECT token_enc FROM studio_cli").fetchone()[0]
            state.DB.execute("UPDATE studio_cli SET token_enc=?", (b"unreadable",))
            assert (await submit(frame))["status"] == 403
            state.DB.execute("UPDATE studio_cli SET token_enc=?", (token,))
            access.set_members(group, [])
            assert (await submit(frame))["status"] == 403
            bridge.deliver(link, {"t": "studio_check", "id": "revoked", "probe": True})
            await asyncio.gather(*bridge.TASKS)
            assert link.sent[-1]["info"] is None
            assert len(calls) == 3 and CONFIG["api_key"] not in str(link.sent)

    studio.c.portal.call(run)


def test_shared_studio_chat_requires_both_accounts_before_creating_a_draft(studio):
    uid, group = configure(studio)
    member = make_user(studio, "member")
    access.set_members(group, [uid, member])
    aid, _ = enroll(studio)
    m = machine()
    m.studio_install = "ready"
    connect(studio, aid, m)
    project = pid("alpha")
    state.DB.execute("INSERT INTO project_members(agent_id,project,user_id,created,role) VALUES(?,?,?,?,'editor')",
                     (aid, project, member, studio.clock[0]))
    signin(studio, "member")
    assert "studio" in studio.c.get("/api/agents").json()["items"][0]
    digest = state.DB.execute("SELECT digest FROM sessions WHERE user_id=?", (member,)).fetchone()[0]
    async def revoke_owner():
        queue = bridge.Watch("test", member, project=project)
        events = code_transport._events(queue, ("snapshot", {}), False, digest, (aid, project), studio=True)
        assert "event: snapshot" in await anext(events)
        access.set_members(group, [member])
        queue.put_nowait(("ev", {"k": "text", "text": "after revocation"}))
        assert "event: closed" in await anext(events)
        await events.aclose()
    studio.c.portal.call(revoke_owner)
    assert "studio" not in studio.c.get("/api/agents").json()["items"][0]
    url = f"/api/code/agents/{aid}/projects/{project}/chats?engine=studio"
    assert studio.c.post(url).status_code == 403
    assert not state.DB.execute("SELECT 1 FROM code_chats WHERE agent_id=?", (aid,)).fetchone()


def test_studio_turn_authorization_expires_and_follows_the_current_project_role(studio):
    uid, group = configure(studio)
    member = make_user(studio, "member")
    access.set_members(group, [uid, member])
    aid, _ = enroll(studio)
    link = connect(studio, aid, machine())
    project = pid("alpha")
    state.DB.execute("INSERT INTO project_members(agent_id,project,user_id,created,role) VALUES(?,?,?,?,'editor')",
                     (aid, project, member, studio.clock[0]))
    args = {"project": project, "chat": "example"}
    studio_cli.configure(member, aid, "turn", args)
    assert studio_cli_api.authorize(link, args["studio_turn"])[0].model == CONFIG["model"]
    state.DB.execute("UPDATE project_members SET role='viewer' WHERE agent_id=? AND user_id=?", (aid, member))
    with pytest.raises(PermissionError):
        studio_cli_api.authorize(link, args["studio_turn"])
    state.DB.execute("UPDATE project_members SET role='editor' WHERE agent_id=? AND user_id=?", (aid, member))
    studio.clock[0] += 86400
    with pytest.raises(PermissionError):
        studio_cli_api.authorize(link, args["studio_turn"])


def test_studio_watch_rechecks_membership_before_the_next_event_without_history(studio):
    uid, group = configure(studio)
    access.set_members(group, [uid])
    signin(studio, "owner")
    digest = state.DB.execute("SELECT digest FROM sessions WHERE user_id=?", (uid,)).fetchone()[0]

    async def watch():
        queue = bridge.Watch("test", uid, project=pid("alpha"))
        events = code_transport._events(queue, ("snapshot", {}), False, digest, studio=True)
        assert "event: snapshot" in await anext(events)
        assert state.DB.execute("SELECT count(*) FROM code_chats").fetchone()[0] == 0
        access.set_members(group, [])
        queue.put_nowait(("ev", {"k": "text", "text": "sample"}))
        assert "event: closed" in await anext(events)
        assert await anext(events, None) is None

    studio.c.portal.call(watch)


def test_studio_relay_enforces_part_and_request_limits_before_decoding(studio, monkeypatch):
    uid, group = configure(studio)
    access.set_members(group, [uid])
    aid, _ = enroll(studio)
    link = connect(studio, aid, machine())
    args = {"project": pid("alpha"), "chat": "example"}
    studio_cli.configure(uid, aid, "turn", args)
    frame = {"id": "a" * 32, "turn": args["studio_turn"], "path": "/v1/messages", "body": "e30=", "more": True}
    monkeypatch.setattr(studio_cli_api, "PART_CHARS", 4)
    monkeypatch.setattr(studio_cli_api, "PARTS_MAX", 1)
    monkeypatch.setattr(studio_cli_api, "PENDING_MAX", 1)

    async def check():
        relay = link.studio_api
        with pytest.raises(ValueError):
            relay.receive(frame | {"body": "longer"})
        relay.receive(frame)
        with pytest.raises(ValueError):
            relay.receive(frame)
        relay.receive(frame | {"id": "b" * 32, "more": False})
        await asyncio.gather(*relay.replies)
        assert link.sent[-1] == {"t": "studio_api", "id": "b" * 32, "status": 429, "end": True}
        pending = list(relay.pending.values())
        relay.close()
        await asyncio.gather(*(r.task for r in pending), return_exceptions=True)
        assert not relay.pending and relay.size == 0

    studio.c.portal.call(check)
    sample = base64.b64encode(b'{"messages":[]}')
    monkeypatch.setattr(studio_cli_api, "JSON_VALUES_MAX", 2)
    assert studio_cli_api._payload([sample]) == {"messages": []}
    monkeypatch.setattr(studio_cli_api, "JSON_VALUES_MAX", 1)
    with pytest.raises(ValueError):
        studio_cli_api._payload([sample])


def test_multipart_messages_and_cancellation_release_the_shared_budget(studio, monkeypatch):
    uid, group = configure(studio)
    access.set_members(group, [uid])
    aid, _ = enroll(studio)
    link = connect(studio, aid, machine())
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"type": "message", "content": []})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            monkeypatch.setattr(state, "HTTP", client)
            args = {"project": pid("alpha"), "chat": "example"}
            studio_cli.configure(uid, aid, "turn", args)
            rid = "a" * 32
            frame = {"id": rid, "turn": args["studio_turn"], "path": "/v1/messages"}
            first = base64.b64encode(b'{"model":"small-test",').decode()
            last = base64.b64encode(b'"max_tokens":90000,"messages":[]}').decode()
            relay = link.studio_api
            relay.receive(frame | {"body": first, "more": True})
            relay.receive(frame | {"body": last})
            await relay.pending[rid].task
            await asyncio.sleep(0)
            assert sent == [{"model": "small-test", "max_tokens": studio_cli.Config().output, "messages": []}]
            assert relay.size == studio_cli_api.buffered == 0
            monkeypatch.setattr(studio_cli_api, "PROCESS_BUDGET", len(first))
            relay.receive(frame | {"body": first, "more": True})
            task = relay.pending[rid].task
            relay.receive(frame | {"body": last})
            await asyncio.gather(task, *relay.replies, return_exceptions=True)
            assert task.cancelled() and link.sent[-1]["status"] == 429
            assert not relay.pending and studio_cli_api.buffered == 0
            relay.receive(frame | {"body": first, "more": True})
            task = relay.pending[rid].task
            relay.receive({"id": rid, "cancel": True})
            await asyncio.gather(task, return_exceptions=True)
            assert not relay.pending and studio_cli_api.buffered == 0

    studio.c.portal.call(run)
    settle(studio)


def test_fifth_studio_request_discards_only_its_own_remaining_chunks(studio):
    uid, group = configure(studio)
    access.set_members(group, [uid])
    aid, _ = enroll(studio)
    m = machine()
    m.studio_install = "ready"
    link = connect(studio, aid, m)
    args = {"project": pid("alpha"), "chat": "example"}
    studio_cli.configure(uid, aid, "turn", args)

    async def run():
        frame = {"t": "studio_api", "turn": args["studio_turn"], "path": "/v1/messages", "body": "e30=", "more": True}
        relay = link.studio_api
        for i in range(5):
            bridge.deliver(link, frame | {"id": str(i) * 32})
        rejected = "4" * 32
        bridge.deliver(link, frame | {"id": rejected, "more": False})
        await asyncio.gather(*relay.replies)
        assert m.studio_frames == [{"t": "studio_api", "id": rejected, "status": 429, "end": True}]
        assert not relay.discarding and len(relay.pending) == 4 and rejected not in relay.pending
        relay.close()
        await asyncio.gather(*(r.task for r in relay.pending.values()), return_exceptions=True)
        assert studio_cli_api.buffered == 0
    studio.c.portal.call(run)
