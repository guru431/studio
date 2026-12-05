"""MCP context pressure uses the selected server, its declared limits and the chat's access rules."""

import json

import httpx
import pytest
from fastapi import HTTPException

import chat
import mcp_sections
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
        schema["messages"] = {"type": "array", "maxItems": message_limit}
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


@pytest.mark.parametrize("maximum", [100, 12])
def test_mcp_message_count_triggers_compaction_even_far_below_token_window(studio, maximum):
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


def test_large_mcp_summary_respects_both_schema_and_context_without_losing_source_characters(studio):
    cid, sid, calls = setup_chat(studio, 32768)
    original = studio.gw.on["/mcp"]

    async def declared(request):
        body = json.loads(request.content)
        result = await original(request)
        if body["method"] == "tools/list":
            data = result.json()
            tool = next(t for t in data["result"]["tools"] if t["name"] == "llm_ask")
            choices = tool["inputSchema"]["properties"]["messages"]["items"]["properties"]["content"]["anyOf"]
            choices[0]["maxLength"] = 3000
            choices[1]["maxItems"] = 16
            choices[1]["items"]["oneOf"][0]["properties"]["text"] = {"type": "string", "maxLength": 2500}
            return httpx.Response(200, json=data)
        return result

    import mcp_sources

    mcp_sources.forget(sid)
    studio.gw.on["/mcp"] = declared
    old = "first-source\n" + "0123456789ab" * 1400 + "\nlast-source"
    sse(turn(studio, cid, old))
    sse(turn(studio, cid, "keep this turn"))
    assert studio.c.post(f"/api/chats/{cid}/compact").status_code == 200
    sent = [
        args["messages"]
        for n, args in calls
        if n == "llm_ask" and args["messages"][0]["content"] == chat.SUMMARY_NOTE
    ]
    assert len(sent) == 1
    parts = sent[0][1]["content"]
    assert 1 < len(parts) <= 16 and all(p["type"] == "text" and len(p["text"]) <= 2500 for p in parts)
    assert old in "".join(p["text"] for p in parts)
    assert studio.c.get(f"/api/chats/{cid}").json()["messages"][0]["content"] == old
    with pytest.raises(HTTPException) as rejected:
        mcp_sections.fit_chat_text([{"role": "user", "content": "long"}], (2, 1, 2))
    assert rejected.value.status_code == 413


def test_mcp_keeps_the_complete_small_source_table_after_manual_compaction(studio):
    cid, _, calls = setup_chat(studio, 32768)
    source = "store,status,units\nEast,accepted,13\nEast,draft,70"
    aid = attach(studio, "ledger.csv", source.encode())["id"]
    sse(turn(studio, cid, "Read the attached ledger.", attachment_ids=[aid]))
    sse(turn(studio, cid, "Plan the delivery."))
    assert studio.c.post(f"/api/chats/{cid}/compact").status_code == 200
    sse(turn(studio, cid, "Apply the revised reserve."))
    actual = [args["messages"] for name, args in calls if name == "llm_ask"][-1]
    assert any(source in m["content"] for m in actual if m["role"] == "user" and isinstance(m["content"], str))


def test_mcp_text_part_splitting_preserves_image_order_and_rejects_part_overflow():
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}}
    old = [
        {
            "role": "user",
            "content": [{"type": "text", "text": "абвгде"}, image, {"type": "text", "text": "end"}],
        }
    ]
    fitted = mcp_sections.fit_chat_text(old, (4, 3, 4))[0]["content"]
    assert fitted == [
        {"type": "text", "text": "абв"},
        {"type": "text", "text": "где"},
        image,
        {"type": "text", "text": "end"},
    ]
    assert old[0]["content"][0]["text"] == "абвгде"
    with pytest.raises(HTTPException) as refused:
        mcp_sections.fit_chat_text(old, (4, 3, 3))
    assert refused.value.status_code == 413


def test_short_summary_fits_a_string_only_mcp_without_reserving_another_round():
    tool={"schema":{"properties":{"messages":{"items":{"properties":{"content":{"type":"string","maxLength":160}}}}}}}
    transcript,batch=chat._summary_plan([{"role":"user","content":"keep ABC"}],32768,3,mcp_tool=tool,seed="previous")
    assert transcript=="user: keep ABC" and batch>=len(transcript)


def test_text_only_mcp_keeps_working_after_its_own_downloadable_reply(studio):
    sid = add(studio)
    calls = service(
        studio.gw,
        catalogs=True,
        catalog_results={
            "llm_ask": {"text": "```txt note.txt\nOne\n```"},
            "models_list": {"data": [{"id": "chat-b", "mode": "chat", "context_length": 12288}]},
        },
    )
    cid = new_chat(studio, model="chat-b", mcp_model_sid=sid)
    assert sse(turn(studio, cid, "Создай note.txt"))[-1] == ("done", {"status": "done"})
    assert studio.c.get(f"/api/chats/{cid}").json()["messages"][-1]["attachments"][0]["name"] == "note.txt"
    followup = turn(studio, cid, "Что было в файле?")
    assert followup.status_code == 200, followup.text
    assert sse(followup)[-1] == ("done", {"status": "done"})
    assert studio.c.post(f"/api/chats/{cid}/compact").status_code == 200
    assert all(isinstance(m["content"], str) for n, args in calls if n == "llm_ask" for m in args["messages"])
    uploaded = attach(studio, "input.txt", b"input")["id"]
    assert turn(studio, cid, "Прочитай", attachment_ids=[uploaded]).status_code == 409
