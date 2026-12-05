import asyncio
import json

import httpx
import pytest

from test_chat import events_of, messages, new_chat
from test_mcp import add
from test_mcp_sections import JOB, service


@pytest.mark.parametrize("offers_cancel", [True, False])
def test_stopping_chat_cancels_only_its_accepted_job_when_supported(studio, offers_cancel):
    sid = add(studio)
    service(studio.gw, catalogs=True, catalog_results={"llm_ask": {"id": JOB}})
    upstream = studio.gw.on["/mcp"]
    polling = asyncio.Event()
    cancelled = []

    async def remote(request):
        body = json.loads(request.content)
        name = body.get("params", {}).get("name")
        if name == "job_status":
            polling.set()
            await asyncio.Event().wait()
        if name == "job_cancel":
            cancelled.append(body["params"]["arguments"])
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"structuredContent": {"status": "cancelled"}},
                },
            )
        response = await upstream(request)
        if offers_cancel and body["method"] == "tools/list":
            content = response.json()
            content["result"]["tools"].append(
                {"name": "job_cancel", "inputSchema": {"type": "object", "properties": {}}}
            )
            return httpx.Response(200, json=content)
        return response

    studio.gw.on["/mcp"] = remote
    cid = new_chat(studio, model="chat-b", mcp_model_sid=sid)
    with studio.c.stream(
        "POST", f"/api/chats/{cid}/turns", json={"text": "Синтетическое задание"}
    ) as response:
        event = next(events_of(response.iter_lines()))
        assert event[0] == "turn"
        studio.c.portal.call(asyncio.wait_for, polling.wait(), 3)
        assert (
            studio.c.post(
                f"/api/chats/{cid}/stop", params={"message_id": event[1]["assistant_message_id"]}
            ).status_code
            == 204
        )
    assert cancelled == ([{"job_id": JOB}] if offers_cancel else [])
    assert messages(studio, cid)[-1]["status"] == "stopped"
