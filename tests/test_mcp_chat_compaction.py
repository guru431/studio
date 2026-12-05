"""MCP context pressure uses the selected server, its declared limits and the chat's access rules."""

import json

import httpx
import pytest

import chat
import state
from test_chat import attach, new_chat, sse, turn
from test_mcp import add
from test_mcp_sections import service


def setup_chat(studio, window, protected=False, message_limit=None):
    sid = add(studio)
    if protected:
        state.DB.execute("UPDATE mcp_servers SET protected=1 WHERE id=?", (sid,))
    schema = {"thinking": {"type": "boolean"}, "max_tokens": {"type": "integer", "maximum": 32768}}
    if message_limit:
        schema["messages"] = {"type":"array","maxItems":message_limit}
    calls = service(
        studio.gw,
        catalogs=True,
        chat_attachments=True,
        chat_sampling=schema,
        catalog_results={
            "models_list": {"data": [{"id": "chat-b", "mode": "chat", "context_length": window}]},
            "llm_ask": {"text": "handoff"},
        },
    )
    cid = new_chat(studio, model="chat-b", mcp_model_sid=sid)
    return cid, sid, calls


def test_auto_and_manual_mcp_summary_reach_only_the_selected_model(studio):
    cid, _, calls = setup_chat(studio, 12288, protected=True)
    for prompt in ("first " * 2200, "second " * 1900, "read the archive"):
        assert sse(turn(studio, cid, prompt))[-1] == ("done", {"status": "done"})
    url = f"/api/chats/{cid}"
    data = studio.c.get(url).json()
    assert data["summary"] and data["chat"]["protected"] and len(data["messages"]) == 6
    sse(turn(studio, cid, "later"))
    assert studio.c.post(url + "/compact").status_code == 200
    requests = [args for name, args in calls if name == "llm_ask"]
    summaries = [r for r in requests if r["messages"][0]["content"] == chat.SUMMARY_NOTE]
    assert len(summaries) >= 2
    assert all(
        r["model"] == "chat-b"
        and "tools" not in r
        and r["max_tokens"] == chat.SUMMARY_TOKENS
        and r["thinking"] is False
        for r in summaries
    )
    sse(turn(studio, cid, "last question"))
    final = [args for name, args in calls if name == "llm_ask"][-1]
    assert (
        "<conversation-summary>" in final["messages"][1]["content"]
        and final["messages"][-1]["content"] == "last question"
    )


@pytest.mark.parametrize("reason", ["unknown-window", "disabled", "cleaner-attachment"])
def test_manual_mcp_summary_obeys_capabilities_and_current_permissions(studio, reason):
    cid, sid, calls = setup_chat(studio, None if reason == "unknown-window" else 12288)
    for text in ("one", "two"):
        sse(turn(studio, cid, text))
    if reason == "disabled":
        state.DB.execute("UPDATE mcp_servers SET enabled=0 WHERE id=?", (sid,))
    if reason == "cleaner-attachment":
        mid = state.DB.execute("SELECT id FROM messages WHERE chat_id=? LIMIT 1", (cid,)).fetchone()[0]
        attachment = attach(studio, "sample.txt", b"sample")
        state.DB.execute(
            "UPDATE attachments SET message_id=?,cleaner_used=1 WHERE id=?", (mid, attachment["id"])
        )
    before = len([1 for n, _ in calls if n == "llm_ask"])
    response = studio.c.post(f"/api/chats/{cid}/compact")
    assert response.status_code == (422 if reason == "disabled" else 409)
    assert len([1 for n, _ in calls if n == "llm_ask"]) == before


def test_owner_can_select_an_untyped_chat_alias_with_only_models_list_and_llm_ask(studio):
    sid = add(studio)
    calls = service(
        studio.gw,
        catalogs=True,
        catalog_results={
            "models_list": {
                "data": [{"id": "alias"}, {"id": "weights-version"}, {"id": "encoder", "mode": "embedding"}]
            }
        },
    )
    original = studio.gw.on["/mcp"]

    async def limited(request):
        response = await original(request)
        if json.loads(request.content)["method"] == "tools/list":
            body = response.json()
            body["result"]["tools"] = [
                t for t in body["result"]["tools"] if t["name"] in ("llm_ask", "models_list")
            ]
            return httpx.Response(200, json=body)
        return response

    studio.gw.on["/mcp"] = limited
    settings = f"/api/mcp-tools/servers/{sid}/models"
    assert studio.c.get("/api/mcp-tools/chat").json()["items"] == []
    assert studio.c.get(settings).json()["sections"]["chat"]["available"] == ["alias", "weights-version"]
    studio.c.put(settings + "/chat", json={"models": ["weights-version", "encoder", "missing"]})
    assert studio.c.get("/api/mcp-tools/chat").json()["items"][0]["models"] == ["weights-version"]
    cid = new_chat(studio, model="weights-version", mcp_model_sid=sid)
    assert "Reply from MCP" in turn(studio, cid, "hello").text
    assert any(n == "llm_ask" and args["model"] == "weights-version" for n, args in calls)


@pytest.mark.parametrize("refusal", ["before-admission", "after-admission"])
def test_mcp_waits_only_for_an_explicit_unaccepted_submission(studio, refusal):
    cid, _, _ = setup_chat(studio, 12288)
    original = studio.gw.on["/mcp"]
    submitted = []

    async def busy(request):
        body = json.loads(request.content)
        name = body.get("params", {}).get("name")
        if name == "llm_ask":
            submitted.append(body["params"]["arguments"]["messages"])

        def result(data, error=False):
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"isError": error, "structuredContent": data},
                },
            )

        if (refusal == "before-admission" and name == "llm_ask" and len(submitted) == 1) or (
            refusal == "after-admission" and name == "job_result"
        ):
            return result({"error": {"code": "queue_full", "message": "busy"}}, True)
        if refusal == "after-admission":
            if name == "llm_ask":
                return result({"id": "job_" + "2" * 32})
            if name == "job_status":
                return result({"status": "completed"})
        return await original(request)

    studio.gw.on["/mcp"] = busy
    events = sse(turn(studio, cid, "once"))
    if refusal == "before-admission":
        assert len(submitted) == 2 and submitted[0] == submitted[1]
        assert [x for x in events if x[0] == "wait"][-1] == ("wait", {})
        assert events[-1] == ("done", {"status": "done"})
    else:
        assert len(submitted) == 1 and events[-1][0] == "error"


@pytest.mark.parametrize("maximum",[100,12])
def test_mcp_message_count_triggers_compaction_even_far_below_token_window(studio,maximum):
    cid, _, calls = setup_chat(studio, 131072, message_limit=maximum)
    now = state.DB.execute("SELECT created FROM chats WHERE id=?", (cid,)).fetchone()[0]
    state.DB.executemany(
        "INSERT INTO messages(id,chat_id,role,content,status,via,created) VALUES(?,?,?,?,'done','server',?)",
        [
            (f"{i:032x}", cid, "user" if i % 2 == 0 else "assistant", f"short message {i}", now)
            for i in range(maximum)
        ],
    )
    assert sse(turn(studio, cid, "last"))[-1] == ("done", {"status": "done"})
    sent = [args["messages"] for n, args in calls if n == "llm_ask"]
    assert any(msg[0]["content"] == chat.SUMMARY_NOTE for msg in sent)
    assert all(len(msg) <= maximum for msg in sent) and sent[-1][-1]["content"].endswith("last")
