"""Права, настройки и канал модели Studio CLI с изолированной тестовой Студией."""
import asyncio
import base64
import json

import httpx

import access
import bridge
import state
import studio_cli
from conftest import make_user, signin
from fake_bridge import connect, enroll, pid, settle
from test_code import machine

ADMIN = "/api/admin/studio-cli"
CONFIG = {"enabled": True, "api_url": "http://192.0.2.50:4000", "api_key": "test-key-not-a-secret",
          "model": "qwen-flash-next", "aliases": {"small": "small-test"}}


def configure(s):
    make_user(s, "admin", is_admin=True)
    uid = make_user(s, "owner")
    signin(s, "admin")
    group = access.create_group("CLI")["id"]
    state.DB.execute("UPDATE settings SET value=? WHERE key='allowlist'", (json.dumps(["192.0.2.50:4000"]),))
    result = s.c.put(ADMIN, json={**CONFIG, "group_id": group})
    assert result.status_code == 200, result.text
    return uid, group


def test_admin_settings_are_structured_and_key_is_bound_to_gateway(studio):
    _, group = configure(studio)
    c = studio.c
    saved = c.get(ADMIN).json()
    assert saved.pop("token_set") and "api_key" not in saved and saved["group_id"] == group
    assert CONFIG["api_key"] not in str(tuple(state.DB.execute("SELECT * FROM studio_cli").fetchone()))
    assert c.put(ADMIN, json={**saved, "context": 1}).status_code == 422
    assert c.put(ADMIN, json={**saved, "hooks": {"start": "unused"}}).status_code == 422
    assert c.put(ADMIN, json={**saved, "group_id": 12345}).status_code == 422
    assert c.put(ADMIN, json={**saved, "effort": "low", "timeout_ms": 4000}).json()["token_set"]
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
    access.set_members(group, [uid])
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
    access.delete_group(group)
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
                await asyncio.gather(*(task for task, _ in link.studio_api.pending.values()))
                return link.sent[-1]

            assert (await submit({**frame, "path": "/v1/other"}))["status"] == 400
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
            bridge.deliver(link, {"t": "studio_check", "id": "retry", "probe": True})
            await asyncio.gather(*bridge.TASKS)
            assert link.sent[-1]["info"] == {"model": CONFIG["model"], "context": 1048576}
            assert link.studio_warning is None
            assert json.loads(calls[-1].content)["max_tokens"] == 1
            access.set_members(group, [])
            assert (await submit(frame))["status"] == 403
            bridge.deliver(link, {"t": "studio_check", "id": "revoked", "probe": True})
            await asyncio.gather(*bridge.TASKS)
            assert link.sent[-1]["info"] is None
            assert len(calls) == 3 and CONFIG["api_key"] not in str(link.sent)

    studio.c.portal.call(run)
    settle(studio)
