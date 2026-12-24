"""Настоящий Kotlin, локальный WebSocket и шлюз без внешних запросов."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from fakes import FakeGateway, GATEWAY_URL
from live_app import start_live_app
from test_ui_browser import enroll_live

pytestmark = [pytest.mark.integration, pytest.mark.timeout(60)]


def test_kotlin_turn_through_fastapi(tmp_path, monkeypatch):
    folder = Path(__file__).parents[1] / "agent-android/core/build/fixture"
    java = shutil.which("java")
    if not java or not folder.is_dir():
        pytest.skip("Соберите :core:fixture под JDK 17")
    calls = []
    handler = FakeGateway.handler

    async def gateway(self, request):
        if request.url.path != "/v1/messages":
            return await handler(self, request)
        body = json.loads(request.content)
        assert body["model"] == "example" and body["stream"] is True and body["output_config"]["effort"] == "high"
        calls.append(body)
        if len(calls) == 1:
            block = {"type": "tool_use", "name": "device_status", "input": {}, "id": "test-call"}
        else:
            assert len(calls) == 2
            result = body["messages"][-1]["content"][0]
            assert result["tool_use_id"] == "test-call" and json.loads(result["content"])["data"]["battery_percent"] == 72
            block = {"type": "text", "text": "Battery 72%"}
        events = [{"type": "message_start"}, {"type": "content_block_start", "index": 0, "content_block": block},
                  {"type": "content_block_stop", "index": 0}, {"type": "message_stop"}]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content="".join(f"data: {json.dumps(item)}\n\n" for item in events))

    monkeypatch.setattr(FakeGateway, "handler", gateway)
    live = start_live_app(tmp_path)
    try:
        aid, key = enroll_live(live, "owner", "Phone")
        with httpx.Client(base_url=live.url, timeout=15, headers={"Origin": live.url}) as client:
            response = client.post("/login", data={"login": "owner", "password": "password-123"})
            assert response.status_code == 303
            client.headers["cookie"] = "; ".join(k + "=" + v for k, v in response.cookies.items())
            client.headers["x-studio-csrf"] = client.get("/api/me").json()["csrf"]
            assert client.put("/api/admin/studio-cli", json={"enabled": True, "api_url": GATEWAY_URL,
                "api_key": "test", "model": "example"}).status_code == 200
            cp = os.pathsep.join(map(str, (folder, folder / "*")))
            with subprocess.Popen([java, "-cp", cp, "studio.agent.android.HarnessKt"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True, encoding="utf-8") as process:
                try:
                    process.stdin.write(json.dumps({"url": live.url, "key": key, "aid": aid}) + "\n")
                    process.stdin.flush()
                    assert process.stdout.readline().strip() == "ready"
                    base = f"/api/code/agents/{aid}"
                    assert client.post(base + "/open", json={"pin": "1324"}).status_code == 204
                    project = client.get(base + "/projects").json()["items"][0]
                    chats = f"{base}/projects/{project['pid']}/chats"
                    chat = client.post(chats + "?engine=studio").json()["chat"]
                    path = chats + "/" + chat
                    assert not client.get(path).json()["items"]
                    response = client.post(path + "/turn", json={"request_id": "a" * 32, "text": "check"})
                    assert "Battery 72%" in response.text and len(calls) == 2
                    assert process.stdout.readline().strip() == "ack"
                    assert client.get(path).json()["items"][-1]["text"] == "Battery 72%"
                finally:
                    process.terminate()
    finally:
        live.stop()
