"""Настоящий Kotlin, локальный WebSocket и шлюз без внешних запросов."""
import base64
import io
import json
import os
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
import pypdfium2
from PIL import Image

from fakes import FakeGateway, GATEWAY_URL
from live_app import start_live_app
from test_ui_browser import enroll_live

pytestmark = [pytest.mark.integration, pytest.mark.timeout(60)]


def first_page():
    pdf, jpeg = io.BytesIO(), io.BytesIO()
    front, back = (Image.new("RGB", (160, 240), color) for color in ("white", "blue"))
    front.paste("red", (20, 20, 140, 220))
    front.save(pdf, "PDF", save_all=True, append_images=[back], creationDate=None, modDate=None)
    with pypdfium2.PdfDocument(pdf.getvalue()) as document:
        assert len(document) == 2
        document[0].render().to_pil().save(jpeg, "JPEG")
    return base64.b64encode(jpeg.getvalue()).decode("ascii")


@pytest.mark.parametrize("scenario", ["battery", "consent", "declined", "wrong_page"])
def test_kotlin_turn_through_fastapi(tmp_path, monkeypatch, scenario):
    folder = Path(__file__).parents[1] / "agent-android/core/build/fixture"
    java = shutil.which("java")
    if not java or not folder.is_dir():
        pytest.skip("Соберите :core:fixture под JDK 17")
    calls = []
    image = first_page() if scenario != "battery" else None
    expected = {"battery": "Battery 72%", "consent": "Red rectangle", "declined": "Local only",
                "wrong_page": "Page unverified"}[scenario]
    handler = FakeGateway.handler

    async def gateway(self, request):
        if request.url.path != "/v1/messages":
            return await handler(self, request)
        body = json.loads(request.content)
        if body["model"] == "reader":
            assert scenario == "consent" and len(calls) == 1
            assert len(body["messages"]) == 1 and "tools" not in body
            picture, instruction = body["messages"][0]["content"]
            assert picture == {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": image}}
            assert instruction["type"] == "text"
            calls.append(body)
            return httpx.Response(200, json={"type": "message", "content": [{"type": "text", "text": expected}]})
        assert body["model"] == "example" and body["stream"] is True and body["output_config"]["effort"] == "high"
        assert not image or image not in json.dumps(body) and "JVBER" not in json.dumps(body)
        calls.append(body)
        if len(calls) == 1:
            name = "device_status" if scenario == "battery" else "pdf_preview"
            args = {} if scenario == "battery" else {"path": "test.pdf"}
            block = {"type": "tool_use", "name": name, "input": args, "id": "test-call"}
        else:
            assert len(calls) == (3 if scenario == "consent" else 2)
            result = body["messages"][-1]["content"][0]
            assert result["tool_use_id"] == "test-call"
            checked = json.loads(result["content"])
            if scenario == "battery":
                assert checked["data"]["battery_percent"] == 72
            elif scenario == "wrong_page":
                assert checked["status"] == "unknown" and not checked["verified"] and checked["changed"] is None
            else:
                assert checked["verified"] and checked["data"]["page"] == 1 and checked["data"]["external"]
                assert checked["data"].get("description") == (expected if scenario == "consent" else None)
            block = {"type": "text", "text": expected}
        assert "private-thinking" not in json.dumps(body)
        events = [{"type": "message_start"},
                  {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
                  {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "private-thinking"}},
                  {"type": "content_block_stop", "index": 0},
                  {"type": "content_block_start", "index": 1, "content_block": block},
                  {"type": "content_block_stop", "index": 1}, {"type": "message_stop"}]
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
                "api_key": "test", "model": "example", "vision_model": "reader"}).status_code == 200
            cp = os.pathsep.join(map(str, (folder, folder / "*")))
            with subprocess.Popen([java, "-cp", cp, "studio.agent.android.HarnessKt"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True, encoding="utf-8") as process:
                try:
                    process.stdin.write(json.dumps({"url": live.url, "key": key, "aid": aid, "jpeg": image,
                        "counter": "2 / 2" if scenario == "wrong_page" else "1 / 2"}) + "\n")
                    process.stdin.flush()
                    assert process.stdout.readline().strip() == "ready"
                    base = f"/api/code/agents/{aid}"
                    assert client.post(base + "/open", json={"pin": "1324"}).status_code == 204
                    project = client.get(base + "/projects").json()["items"][0]
                    chats = f"{base}/projects/{project['pid']}/chats"
                    chat = client.post(chats + "?engine=studio").json()["chat"]
                    path = chats + "/" + chat
                    assert not client.get(path).json()["items"]
                    asks = 0
                    with client.stream("POST", path + "/turn", json={"request_id": "a" * 32, "text": "check"}) as response:
                        assert response.status_code == 200
                        event = ""
                        for line in response.iter_lines():
                            if line.startswith("event:"):
                                event = line[6:].strip()
                            if event == "ask" and line.startswith("data:"):
                                card = json.loads(line[5:])
                                assert not card["always"] and card["input"]["model"] == "reader"
                                assert card["input"]["recipient"] == "example" and card["input"]["page"] == 1
                                assert len(calls) == 1
                                asks += 1
                                answer = {"request_id": card["request_id"],
                                          "decision": "allow" if scenario == "consent" else "deny"}
                                assert client.post(path + "/answer", json=answer).status_code == 204
                    assert asks == int(scenario in ("consent", "declined"))
                    assert [call["model"] for call in calls] == (
                        ["example", "reader", "example"] if scenario == "consent" else ["example", "example"])
                    assert process.stdout.readline().strip() == "ack"
                    assert client.get(path).json()["items"][-1]["text"] == expected
                finally:
                    process.terminate()
    finally:
        live.stop()
