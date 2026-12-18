"""Окно контекста «Чата» (спека п. 31): знаков на токен — по `model_facts.ratio`, окно — ручное значение профиля,
затем список моделей шлюза, затем запомненное (`model_facts.window`), затем параметры модели подключения. Описания
инструментов входят в проверку хода; отказ шлюза по длине — один повтор со сжатием, потом слова."""
import json
import math

import httpx
import pytest

import chat
import chat_context
import state
from conftest import add_gateway
from fakes import GATEWAY_CONTEXT_WINDOW
from test_chat import messages, new_chat, sse, turn, window
from test_mcp_dialog import HOST, server, tool


def limit_of(studio, cid):
    r = studio.c.post(f"/api/chats/{cid}/estimate", json={"text": ""})
    assert r.status_code == 200, r.text
    return r.json()["limit"]


@pytest.mark.parametrize("reject_retry", [False, True])
def test_real_length_refusal_after_estimated_compaction_can_fold_remaining_old_turns_once(studio, reject_retry):
    add_gateway(studio)
    cid = new_chat(studio)
    for i in range(5):
        assert sse(turn(studio,cid,f"archive-{i} " + "abcd"*2000))[-1][1]["status"]=="done"
    window(studio,16384)
    requests, summaries = [], []
    async def actual_window(request):
        body=json.loads(request.content)
        if body["messages"][0]["content"]==chat.SUMMARY_NOTE:
            summaries.append(body["messages"][1]["content"])
            studio.gw.chat_script.append([f"handoff-{len(summaries)}"])
            return await studio.gw.builtin(request)
        requests.append(body["messages"])
        if len(requests)==1 or reject_retry:
            return httpx.Response(400,json={"error":{"message":"maximum context length exceeded"}})
        studio.gw.chat_script.append(["finished"])
        return await studio.gw.builtin(request)
    studio.gw.on["/v1/chat/completions"]=actual_window
    result=sse(turn(studio,cid,"last instruction"))
    assert len(requests)==2 and len(requests[0])>2 and len(requests[1])==2
    assert len(summaries)>=2 and any("handoff-1" in s for s in summaries[1:])
    assert requests[1][-1]["content"].endswith("last instruction")
    assert result[-1][0]==("error" if reject_retry else "done")
    assert len(messages(studio,cid))==12


def test_window_is_manual_then_listed_then_remembered_then_configured(studio):       # п. 31(б)
    gw = add_gateway(studio); cid = new_chat(studio); url = f"/api/connections/{gw}/profile"
    window(studio, 65536)
    assert limit_of(studio, cid) == 65536                                  # список шлюза сильнее настроек модели
    assert state.DB.execute("SELECT window FROM model_facts WHERE connection_id = ? AND model = ?",
                            (gw, "local-gemma-abl")).fetchone()[0] == 65536
    assert studio.c.put(url, json={"params": {"context_window": 32768}}).status_code == 200
    assert limit_of(studio, cid) == 32768                                  # ручное у подключения
    studio.c.put(url, json={"params": {"context_window": 32768},
                            "model_params": {"local-gemma-abl": {"context_window": 16384}}})
    assert limit_of(studio, cid) == 16384                                  # ручное у модели — сильнее
    studio.c.put(url, json={})

    async def down(request):
        return httpx.Response(503)
    studio.gw.on["/v1/models"] = down
    chat.LIMITS.clear()
    assert limit_of(studio, cid) == 65536                                  # список не прочитан — запомненное
    state.DB.execute("DELETE FROM model_facts")
    assert limit_of(studio, cid) == GATEWAY_CONTEXT_WINDOW


@pytest.mark.parametrize("metadata, limit", [
    ({"max_input_tokens": 131072}, 131072),
    ({"max_input_tokens": 1048576}, 1048576),
    ({"max_model_len": 262144}, 262144),
    ({"model_info": {"max_input_tokens": 98304}}, 98304),
])
def test_api_chat_estimate_reads_the_model_window_across_catalog_shapes(studio, metadata, limit):
    add_gateway(studio)
    studio.gw.models = [{"id": "local-gemma-abl", **metadata}]
    assert limit_of(studio, new_chat(studio)) == limit


def test_s06_alias_follows_the_loaded_model_in_the_menu_and_the_open_chat(studio):
    from conftest import add_connection
    alias = "qwen-27b"
    conn_id = add_connection(studio, base_url="http://10.77.1.15:4000", token=studio.gw.TOKEN,
                             chat_models=(alias,))
    state.DB.execute("UPDATE connections SET s06 = 1 WHERE id = ?", (conn_id,))
    loaded = {"service": "vllm", "available": True, "client_alias": alias,
              "gateway_fast_alias": alias + "-fast", "models": ["version-a", alias]}

    async def limits(request):
        return httpx.Response(200, json={"services": [loaded]})

    studio.gw.on["/limits"] = limits
    studio.gw.models = [{"id": alias, "max_input_tokens": 98304},
                        {"id": "version-a", "max_input_tokens": 1048576}]
    chat_id = new_chat(studio, connection_id=conn_id, model=alias)
    def menu():
        return {m["id"]: m.get("context_length") for m in
                studio.c.get(f"/api/connections/{conn_id}/models").json()["items"]}

    assert menu()[alias] == limit_of(studio, chat_id) == 1048576
    assert studio.c.put(f"/api/connections/{conn_id}/profile",
                        json={"params": {"context_window": 300000}}).status_code == 200
    assert limit_of(studio, chat_id) == 300000
    # A narrower deployment replaces the same alias. Its version is not granted to this client.
    loaded.update(models=[alias, "version-b"], limits={"context_window": 204800})
    studio.gw.models = [{"id": alias, "max_input_tokens": 98304}]
    assert menu() == {alias: 204800}
    assert sse(turn(studio, chat_id, "continue after the switch"))[-1][0] == "done"
    assert limit_of(studio, chat_id) == 204800
    loaded["available"] = False
    assert menu()[alias] == 98304
    studio.clock[0] += 6
    assert limit_of(studio, chat_id) == 98304


def test_model_list_failure_is_cached_briefly_and_endpoint_change_clears_facts(studio):
    gw = add_gateway(studio); cid = new_chat(studio)
    window(studio, 65536)
    assert limit_of(studio, cid) == 65536
    state.DB.execute("UPDATE model_facts SET ratio = 2.0 WHERE connection_id = ?", (gw,))
    assert studio.c.patch(f"/api/connections/{gw}", json={"name": "Новое имя"}).status_code == 200
    assert state.DB.execute("SELECT ratio FROM model_facts WHERE connection_id = ?", (gw,)).fetchone()[0] == 2.0

    seen = []
    async def down(request):
        seen.append(request.url.host)
        return httpx.Response(503)

    studio.gw.on["/v1/models"] = down
    chat.LIMITS.clear()
    assert limit_of(studio, cid) == limit_of(studio, cid) == 65536
    assert seen == ["10.77.1.15"]
    studio.clock[0] += chat.CONTEXT_RETRY_SEC + 1
    assert limit_of(studio, cid) == 65536 and len(seen) == 2
    state.DB.execute("UPDATE settings SET value = ? WHERE key = 'allowlist'",
                     (json.dumps(["10.77.1.15:4000", "10.77.1.16:4000"]),))
    r = studio.c.patch(f"/api/connections/{gw}", json={"base_url": "http://10.77.1.16:4000", "token": studio.gw.TOKEN})
    assert r.status_code == 200, r.text
    assert state.DB.execute("SELECT 1 FROM model_facts WHERE connection_id = ?", (gw,)).fetchone() is None
    assert limit_of(studio, cid) == GATEWAY_CONTEXT_WINDOW and seen[-1] == "10.77.1.16"


def test_ratio_from_model_facts_scales_the_count(studio):                          # п. 31(а)
    text = [{"role": "user", "content": "я" * 6000}]
    assert (chat.estimate_tokens(text), chat.estimate_tokens(text, 2.0)) == (2000, 3000) and chat.DEFAULT_RATIO == 3.0
    specs = [{"type": "function", "function": {"name": "t", "description": "д" * 600, "parameters": {}}}]
    assert chat.spec_tokens(specs, 2.0) == math.ceil(len(json.dumps(specs, ensure_ascii=False)) / 2)
    gw = add_gateway(studio); cid = new_chat(studio)
    before = studio.c.post(f"/api/chats/{cid}/estimate", json={"text": "я" * 6000}).json()["tokens"]
    # окно из списка уже записано в эту пару (`model_facts.window`): отношение — только своим столбцом
    state.DB.execute("INSERT INTO model_facts(connection_id, model, ratio, updated) VALUES (?, ?, 2.0, ?)"
                     " ON CONFLICT(connection_id, model) DO UPDATE SET ratio = excluded.ratio,"
                     " updated = excluded.updated", (gw, "local-gemma-abl", studio.clock[0]))
    after = studio.c.post(f"/api/chats/{cid}/estimate", json={"text": "я" * 6000}).json()["tokens"]
    assert after == pytest.approx(before * 1.5, rel=0.01)


def test_turn_check_counts_tool_descriptions(studio):                              # п. 31(в)
    add_gateway(studio); cid = new_chat(studio)
    server(studio, "/mine", tools=[tool(f"t{n}", description="д" * 1000) for n in range(12)])
    mine = studio.c.post("/api/mcp", json={"name": "Mine", "url": HOST + "/mine"}).json()["id"]
    studio.c.patch(f"/api/chats/{cid}", json={"mcp_ids": [mine]})
    window(studio, chat.RESERVE_TOKENS + 3000)                 # сообщение помещается, с описаниями 12 инструментов — нет
    r = turn(studio, cid, "Привет")
    assert (r.status_code, r.json()["detail"]["code"]) == (413, "context") and messages(studio, cid) == []
    assert r.json()["detail"]["message"].startswith(chat.CONTEXT_WORDS)
    studio.c.patch(f"/api/chats/{cid}", json={"mcp_ids": []})
    assert sse(turn(studio, cid, "Привет"))[-1] == ("done", {"status": "done"})


def test_turn_without_a_known_window_skips_tool_descriptions(studio, monkeypatch):
    """Окно модели не известно (`limit` None) — проверки окна нет, и ход не ждёт каталоги MCP (`_turn_specs`)."""
    gw = add_gateway(studio)
    studio.c.put(f"/api/sections/chat/links/{gw}", json={"models": ["local-gemma-abl", "gemma4-abl"]})
    cid = new_chat(studio, connection_id=gw, model="gemma4-abl")
    asked, real = [], chat_context._turn_specs

    async def spy(uid, row, conn, model, user_text="", attachments=()):
        asked.append(model)
        return await real(uid, row, conn, model, user_text, attachments)
    monkeypatch.setattr(chat_context, "_turn_specs", spy)
    assert limit_of(studio, cid) is None
    asked.clear()                                                          # оценка (`/estimate`) зовёт всегда
    assert sse(turn(studio, cid, "Привет"))[-1] == ("done", {"status": "done"})
    assert asked == []
    window(studio, 65536, model="gemma4-abl")
    assert sse(turn(studio, cid, "Ещё"))[-1] == ("done", {"status": "done"})
    assert asked == ["gemma4-abl"]


def test_context_refusal_retries_once_with_compaction_then_refuses_in_words(studio):   # п. 31(г)
    add_gateway(studio); cid = new_chat(studio)
    studio.gw.chat_script = [["Ответ-1"], ["Ответ-2"]]
    sse(turn(studio, cid, "Вопрос-1")); sse(turn(studio, cid, "Вопрос-2"))
    refuse, seen = [1], []

    async def completions(request):
        body = json.loads(request.content)
        seen.append(body)
        summary = body["messages"][0]["role"] == "system" and body["messages"][0]["content"] == chat.SUMMARY_NOTE
        if not summary and refuse[0] > 0:
            refuse[0] -= 1
            return httpx.Response(400, json={"error": {"message": "This model's maximum context length is 8192 tokens."}})
        return await studio.gw.builtin(request)
    studio.gw.on["/v1/chat/completions"] = completions
    studio.gw.chat_usage = {"prompt_tokens": 100, "completion_tokens": 10}
    studio.gw.chat_script = [["Пересказ двух ходов."], ["Ответ-3"]]
    events = sse(turn(studio, cid, "Вопрос-3"))
    assert events[-1] == ("done", {"status": "done"}) and ("recovery", {"stage": "summary"}) in events
    assert len(seen) == 3                                                  # отказ, пересказ, повтор
    assert seen[2]["messages"][1]["content"] == chat.SUMMARY_BLOCK.format("Пересказ двух ходов.") + "Вопрос-3"
    reply = messages(studio, cid)[-1]
    assert reply["content"] == "Ответ-3" and reply["usage"] == {"in": 100, "out": 10}  # круга пересказа нет в расходе
    refuse[0] = 9                                                          # отказ и после сжатия
    events = sse(turn(studio, cid, "Вопрос-4"))
    assert events[-1][0] == "error" and events[-1][1]["message"].startswith(chat.CONTEXT_WORDS)
    assert len(seen) == 6                                                  # отказ, пересказ, отказ — третьего нет


def test_context_refusal_round_returns_the_round_text_not_the_gateway_body(studio, monkeypatch):
    """Договор `StreamTask._round`: четвёртый элемент — текст круга; у отказа по длине его нет, тело ошибки шлюза
    туда не попадает."""
    add_gateway(studio); cid = new_chat(studio)
    rounds, real = [], chat.StreamTask._round

    async def spy(self, *args, **kwargs):
        out = await real(self, *args, **kwargs)
        rounds.append(out)
        return out
    monkeypatch.setattr(chat.StreamTask, "_round", spy)
    studio.gw.chat_error = (400, {"error": {"message": "This model's maximum context length is 8192 tokens"}})
    assert sse(turn(studio, cid))[-1] == ("error", {"message": chat.TOO_LONG_WORDS})
    assert rounds == [(None, chat.TOO_LONG, [], "")]


def test_short_followup_does_not_send_the_text_already_rejected_by_the_tokenizer(studio):
    add_gateway(studio)
    cid = new_chat(studio)
    rejected = "SYNTHETIC-DENSE-INPUT"
    sent = []

    async def actual_limit(request):
        body = json.loads(request.content)
        sent.append(body["messages"])
        if rejected in json.dumps(body["messages"]):
            return httpx.Response(400, json={"error": {"message": "request exceeds the context window: "
                                            "prompt (1245272 tokens) + max tokens (8192) exceeds the context (1048576)"}})
        return await studio.gw.builtin(request)

    studio.gw.on["/v1/chat/completions"] = actual_limit
    assert sse(turn(studio, cid, rejected))[-1][0] == "error"
    assert sse(turn(studio, cid, "продолжим"))[-1][0] == "done"
    assert rejected not in json.dumps(sent[-1])
    assert messages(studio, cid)[0]["content"] == rejected


def test_context_refusal_from_a_profile_max_tokens_names_the_parameter(studio):
    """Предел ответа профиля (на модель) не меньше окна без запаса: отказ шлюза по длине — слова о параметре
    профиля, без сжатия и без записи пересказа (`chats.summary`): сжатие не помогло бы."""
    gw = add_gateway(studio); cid = new_chat(studio)
    studio.gw.chat_script = [["Ответ-1"], ["Ответ-2"]]
    sse(turn(studio, cid, "Вопрос-1")); sse(turn(studio, cid, "Вопрос-2"))
    window(studio, 65536)
    big = 65536 - chat.RESERVE_TOKENS
    r = studio.c.put(f"/api/connections/{gw}/profile", json={"model_params": {"local-gemma-abl": {"max_tokens": big}}})
    assert r.status_code == 200, r.text
    seen = []

    async def completions(request):                                         # отказ vLLM — только с большим пределом
        body = json.loads(request.content)
        seen.append(body)
        if body.get("max_tokens") != big:
            return await studio.gw.builtin(request)
        return httpx.Response(400, json={"error": {"message": (
            "This model's maximum context length is 65536 tokens. However, you requested 66000 tokens "
            f"({66000 - big} in the messages, {big} in the completion).")}})
    studio.gw.on["/v1/chat/completions"] = completions
    studio.gw.chat_script = [["Пересказ двух ходов."]]
    events = sse(turn(studio, cid, "Вопрос-3"))
    assert state.DB.execute("SELECT summary FROM chats WHERE id = ?", (cid,)).fetchone()[0] is None
    assert len(seen) == 1 and seen[0]["max_tokens"] == big                 # без пересказа и без повтора
    assert ("recovery", {"stage": "summary"}) not in events
    assert events[-1] == ("error", {"message": chat.PARAM_TOO_BIG})
    assert not chat.PARAM_TOO_BIG.startswith(chat.CONTEXT_WORDS)          # «Новый диалог с итогом» не поможет
