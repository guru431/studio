"""Per-chat sampling overrides are stored and applied to completion requests."""
import json

import httpx

import chat_sampling
import profiles
from conftest import add_connection, add_gateway
from test_chat import messages, new_chat, sse, turn
from test_chat_pending import answer, pending_of
from test_chat_web import call


def test_catalogue_keeps_computed_policies_without_fabricating_values():
    raw = {
        "thinking_token_budget": {"supported": True, "default_mode": "automatic"},
        "reasoning_effort": {"supported": False, "default": "high", "default_mode": "template"},
        "min_p": {"supported": True, "default": 0, "default_mode": "automatic"},
    }
    assert chat_sampling.catalogue(raw) == {
        "thinking_token_budget": {"supported": True, "default": None, "default_mode": "automatic"},
        "reasoning_effort": {"supported": False, "default": None},
        "min_p": {"supported": True, "default": 0},
    }


def test_managed_api_catalogue_reads_generation_metadata_for_the_selected_model(studio):
    conn = add_gateway(studio)
    model = "local-gemma-abl"
    reported = {"top_k": {"supported": True, "default": 20}, "min_p": {"supported": False, "default": None}}

    async def groups(_request):
        return httpx.Response(200, json={"data": [
            {"model_group": "another-model", "custom_metadata": {"generation_parameters": "{}"}},
            {"model_group": model, "custom_metadata": {"generation_parameters": json.dumps(reported)}},
        ]})

    studio.gw.on["/model_group/info"] = groups
    body = {"connection_id": conn, "model": model}
    response = studio.c.post("/api/chats/model-parameters", json=body)
    assert response.status_code == 200 and response.json() == reported

    studio.gw.models[0]["parameters"] = {"top_k": {"supported": True, "default": 12}}
    studio.gw.requests.clear()
    response = studio.c.post("/api/chats/model-parameters", json=body)
    assert response.json()["top_k"]["default"] == 12
    assert "/model_group/info" not in {request.url.path for request in studio.gw.requests}


def test_direct_chat_sampling_overrides_model_profile_and_can_be_reset(studio):
    conn = add_connection(studio)
    model = "local-gemma-abl"
    assert studio.c.put(f"/api/connections/{conn}/profile", json={"params": {"top_p": 0.9},
                        "model_params": {model: {"temperature": 0.7}}}).status_code == 200
    path = "/api/chats"
    created = studio.c.post(path, json={"connection_id": conn, "model": model, "sampling": {"temperature": 0}})
    assert created.status_code == 201 and created.json()["sampling"] == {"temperature": 0}
    cid = created.json()["id"]
    saved = f"{path}/{cid}"
    assert studio.c.get(saved).json()["chat"]["sampling"] == {"temperature": 0}
    assert studio.c.patch(saved, json={"sampling": {"top_p": 0}}).status_code == 422
    assert studio.c.patch(saved, json={"sampling": {"temperature": True}}).status_code == 422
    assert studio.c.patch(saved, json={"sampling": {"max_tokens": 100}}).status_code == 422
    direct = turn(studio, cid).json()
    assert direct["params"] == {"temperature": 0, "top_p": 0.9} and direct["sampling"] == ["temperature"]
    assert studio.c.patch(saved, json={"sampling": {}}).json()["sampling"] == {}
    other = new_chat(studio, connection_id=conn, model=model)
    assert turn(studio, other).json()["params"] == {"temperature": 0.7, "top_p": 0.9}


def test_server_chat_sampling_reaches_the_provider_and_continues_after_pause(studio):
    conn = add_gateway(studio)
    cid = new_chat(studio, connection_id=conn, model="local-gemma-abl")
    settings = {"temperature": 0.4, "top_p": 0.75}
    assert studio.c.patch(f"/api/chats/{cid}", json={"sampling": settings}).json()["sampling"] == settings
    studio.gw.chat_script = [{"tool_calls": [call("ask_user", question="Цвет?", options=["Красный"])]}, ["Красный."]]
    shown = pending_of(sse(turn(studio, cid, "Рисунок")))
    assert sse(answer(studio, cid, shown["id"], "answer", "Красный"))[-1] == ("done", {"status": "done"})
    for request in studio.gw.chat_requests[-2:]:
        assert {key: request[key] for key in settings} == settings

    studio.gw.chat_error = (400, {"error": {"message": "Unsupported parameter: temperature"}})
    sse(turn(studio, cid, "Ещё"))
    assert messages(studio, cid)[-1]["error"] == profiles.SAMPLING_REFUSED.format("temperature")


def test_extended_sampling_reaches_api_and_reported_values_are_independent(studio):
    conn = add_connection(studio)
    cid = new_chat(studio, connection_id=conn, model="local-gemma-abl")
    sampling = {"top_k": 32, "min_p": 0.03, "thinking_token_budget": 4096, "reasoning_effort": "high"}
    url = f"/api/chats/{cid}"
    assert studio.c.patch(url, json={"sampling": sampling}).json()["sampling"] == sampling
    direct = turn(studio, cid).json()
    assert {key: direct["params"][key] for key in sampling} == sampling
    response = studio.c.put(f"{url}/messages/{direct['assistant_message_id']}",
                            json={"status": "done", "content": "ok", "applied_parameters": {"top_k": 24}})
    assert response.status_code == 200
    assert messages(studio, cid)[-1]["applied_parameters"] == {"top_k": 24}
