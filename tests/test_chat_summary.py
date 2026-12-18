"""Хранимый пересказ ранней части диалога и «Сжать сейчас» (спека 2026-11-25-studio-skills-status-local-models,
п. 30, решение 14): пересказ хранится у диалога и переиспользуется, новое сжатие строится из прежнего пересказа,
правка пересказанной части его сбрасывает, текст последнего навыка остаётся дословным. В журнал — без текстов."""
import json
import logging

import httpx
import pytest

import chat
import chat_context
import chat_summary_plan
import chat_shares
import cleaner_route
import sections
import state
from conftest import add_connection, add_gateway, make_user, signin
from test_chat import attach, done_transcript, events_of, from_transcript, messages, new_chat, sse, turn
from test_cleaner_forced import CLEANER_HOSTS, owner_id
from test_cleaner_route_chat import allow, cleaner_gw, routed_chat, settings  # noqa: F401 (фикстура)
from test_knowledge import small_model
from test_shared_integrations import MODEL, add_models

OLD = ("ABCD " * 2800).rstrip()                  # ≈ 4,7 тыс. токенов
SKILL = "НАВЫК: разбери по частям."


def tiny(studio) -> str:
    """Диалог шлюза: ход OLD на большой модели, затем модель `tiny` с окном 8192 — следующий ход сжимает историю."""
    gw = add_gateway(studio)
    cid = new_chat(studio)
    sse(turn(studio, cid, OLD))
    small_model(studio, cid, gw, 8192)
    chat.LIMITS.clear()
    return cid


def three_turns(studio) -> str:
    cid = new_chat(studio)
    studio.gw.chat_script = [["Ответ-1"], ["Ответ-2"], ["Ответ-3"]]
    for text in ("Вопрос-1 про бирюзу", "Вопрос-2", "Вопрос-3"):
        assert sse(turn(studio, cid, text))[-1] == ("done", {"status": "done"})
    return cid


def stored(cid):
    return state.DB.execute("SELECT summary, summary_upto, summary_at FROM chats WHERE id = ?", (cid,)).fetchone()


def compact(studio, cid):
    return studio.c.post(f"/api/chats/{cid}/compact")


def code(r) -> tuple:
    return r.status_code, r.json()["detail"]["code"]


def with_skill(message_id: str, text: str) -> None:
    """Сообщение с навыком — как его запишет задача 10: текст навыка в начале, отметка `messages.skill`."""
    state.DB.execute("UPDATE messages SET content = ? || char(10, 10) || content, skill = ? WHERE id = ?",
                     (text, json.dumps({"name": "Разбор", "chars": len(text), "parts": False}, ensure_ascii=False),
                      message_id))


def test_auto_summary_is_stored_and_the_next_turn_reuses_it(studio):
    cid = tiny(studio); studio.gw.chat_reply = ["Пересказ: план в out/план.docx."]    # и партии пересказа, и ответ
    assert ("recovery", {"stage": "summary"}) in sse(turn(studio, cid, "Дополни"))
    asked = studio.gw.chat_requests[1]
    assert asked["messages"][0]["content"] == chat.SUMMARY_NOTE and "under 500 words" in chat.SUMMARY_NOTE
    assert asked["max_tokens"] == chat.SUMMARY_TOKENS == 2048 and "tools" not in asked
    first, row = messages(studio, cid), stored(cid)
    assert (row["summary"], row["summary_upto"]) == ("Пересказ: план в out/план.docx.", first[1]["id"])
    assert studio.c.get(f"/api/chats/{cid}").json()["summary"] == {"upto": first[1]["id"], "at": row["summary_at"]}
    assert studio.c.get(f"/api/chats/{cid}/summary").json() == {"text": row["summary"]}
    count = len(studio.gw.chat_requests)
    sse(turn(studio, cid, "Ещё"))
    sent = studio.gw.chat_requests[-1]["messages"]
    assert len(studio.gw.chat_requests) == count + 1                       # пересказ не считается заново
    assert sent[1]["content"].startswith(chat.SUMMARY_BLOCK.format(row["summary"])) and "ABCD" not in json.dumps(sent)
    assert len(messages(studio, cid)) == 6 and messages(studio, cid)[0]["content"] == OLD   # история на месте


def test_summary_stays_out_of_the_share_link_the_export_and_the_log(studio, caplog):     # спека п. 30
    """Пересказ — только для модели: ни в ссылке «Поделиться» (снимок после PIN), ни в экспорте Markdown, ни в журнале."""
    caplog.set_level(logging.INFO)
    secret = "Пересказ: бирюзовый план в out/секрет.docx."
    cid = tiny(studio); studio.gw.chat_reply = [secret]
    assert ("recovery", {"stage": "summary"}) in sse(turn(studio, cid, "Дополни"))
    assert stored(cid)["summary"] == secret
    exported = studio.c.post(f"/api/chats/{cid}/export", json={"format": "md"})
    assert exported.status_code == 200 and "Дополни" in exported.text
    assert exported.text.count(secret) == 1                                # ответ хода — да, пересказ отдельно — нет
    assert chat.SUMMARY_BLOCK.split("{0}")[0].strip() not in exported.text
    state.DB.execute("UPDATE chats SET summary = ? WHERE id = ?", ("Только пересказ: лазурь.", cid))
    exported = studio.c.post(f"/api/chats/{cid}/export", json={"format": "md"})
    assert exported.status_code == 200 and "лазурь" not in exported.text
    created = studio.c.post(f"/api/chats/{cid}/share", json={"pin": "0123"})
    assert created.status_code == 201, created.text
    token = created.json()["url"].rsplit("#", 1)[1]
    studio.c.cookies.clear()
    shared = studio.c.post("/share/unlock", json={"token": token, "pin": "0123"})
    assert shared.status_code == 200 and "Дополни" in shared.text
    assert "лазурь" not in shared.text and "conversation-summary" not in shared.text and "summary" not in shared.json()
    assert "бирюз" not in caplog.text and "лазурь" not in caplog.text and "секрет" not in caplog.text


def test_summary_cut_by_length_is_accepted(studio):                        # находка FINDINGS 2026-11-25
    cid = tiny(studio); studio.gw.chat_reply = ["Пересказ оборван на полусло"]

    async def completions(request: httpx.Request) -> httpx.Response:
        first = json.loads(request.content)["messages"][0]["content"]
        studio.gw.chat_ending = "length" if first == chat.SUMMARY_NOTE else "stop"
        return studio.gw._chat(request)

    studio.gw.on["/v1/chat/completions"] = completions
    assert sse(turn(studio, cid, "Дополни"))[-1] == ("done", {"status": "done"})
    assert stored(cid)["summary"] == "Пересказ оборван на полусло"


def test_compact_now_keeps_the_last_turn_and_builds_on_the_previous_summary(studio, caplog):
    caplog.set_level(logging.INFO)
    add_gateway(studio); cid = three_turns(studio); ms = messages(studio, cid)
    studio.gw.chat_script = [["Итог: говорили про бирюзу."], ["Ответ-4"], ["Итог-2"]]
    r = compact(studio, cid)
    assert r.status_code == 200 and set(r.json()) == {"summary_upto", "tokens", "limit"}
    assert r.json()["summary_upto"] == ms[3]["id"] and r.json()["limit"] == 131072
    prompt = studio.gw.chat_requests[-1]["messages"][1]["content"]
    assert "Вопрос-1 про бирюзу" in prompt and "Ответ-2" in prompt and "Вопрос-3" not in prompt
    sse(turn(studio, cid, "Вопрос-4"))
    sent = studio.gw.chat_requests[-1]["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "user"]
    assert sent[1]["content"] == chat.SUMMARY_BLOCK.format("Итог: говорили про бирюзу.") + "Вопрос-3"
    assert compact(studio, cid).status_code == 200                         # новое сжатие — из прежнего и нового
    prompt = studio.gw.chat_requests[-1]["messages"][1]["content"]
    assert prompt.startswith("Summary so far:\nИтог: говорили про бирюзу.\n\nTranscript:\nuser: Вопрос-3")
    assert "Вопрос-1" not in prompt and stored(cid)["summary"] == "Итог-2" and len(messages(studio, cid)) == 8
    assert "Итог" not in caplog.text and "бирюз" not in caplog.text        # журнал — без текстов
    uid = state.DB.execute("SELECT user_id FROM chats WHERE id = ?", (cid,)).fetchone()[0]
    assert "Итог-2" not in json.dumps(chat_shares.regular_snapshot(uid, cid)[0], ensure_ascii=False)


@pytest.mark.parametrize("second_echo", [False, True])
def test_last_reply_cannot_replace_the_existing_handoff(studio, second_echo):
    add_gateway(studio)
    cid = three_turns(studio)
    original = "Keep the exact case number and deliver the revised document on Monday."
    studio.gw.chat_script = [[original], ["Last answer"]]
    assert compact(studio, cid).status_code == 200
    before = tuple(stored(cid))
    sse(turn(studio, cid, "Continue this case"))
    echo = "Ответ-3"
    studio.gw.chat_script = [[echo], [echo if second_echo else original + " A revision was requested."]]
    count = len(studio.gw.chat_requests)
    response = compact(studio, cid)
    assert len(studio.gw.chat_requests) == count + 2
    if second_echo:
        assert code(response) == (502, "upstream")
        assert tuple(stored(cid)) == before
    else:
        assert response.status_code == 200
        assert stored(cid)["summary"] == original + " A revision was requested."
    assert len(messages(studio, cid)) == 8


def test_two_compactions_preserve_a_real_table_and_previously_selected_codes(studio):
    add_gateway(studio)
    cid = new_chat(studio)
    table = "site,status,qty\nS,ok,13\nS,draft,70"
    aid = attach(studio, "orders.csv", table.encode())["id"]
    opening = "Дело CASE-501. Выведи строки в порядке N,S,W."
    studio.gw.chat_script = [["Noted."], ["**ID-719**\n\nDiscarded option ID-883."],
                             ["ID-426;HOLD;13"], ["First handoff."]]
    sse(turn(studio, cid, opening, attachment_ids=[aid]))
    sse(turn(studio, cid, "Choose ID-719 or ID-883."))
    sse(turn(studio, cid, "Select the identifier from the row.\nID-426;HOLD;13"))
    assert compact(studio, cid).status_code == 200
    studio.gw.chat_script = [["OK"], ["Revised handoff. " * 650 + "ID-426"], ["Final answer"]]
    sse(turn(studio, cid, "Transfer the reserve"))
    assert compact(studio, cid).status_code == 200
    summary = stored(cid)["summary"]
    assert table in summary and "ID-719" in summary and "ID-426" in summary and "ID-883" not in summary
    assert opening in summary
    assert sse(turn(studio, cid, "Deliver the revised report."))[-1][0] == "done"
    assert summary in studio.gw.chat_requests[-1]["messages"][1]["content"]


def test_verbatim_handoff_respects_budget_and_only_uses_eligible_documents():
    import chat_handoff
    first = '<document name="orders.csv">\nstatus,qty\nok,13\n</document>'
    other = '<document name="private.csv">\nstatus,qty\ndraft,70\n</document>'
    turns = [{"role": "user", "content": first + "\n\n" + other + "\n\nChoose A-13."},
             {"role": "assistant", "content": "A-13"}]
    result = chat_handoff.retain("Handoff", "", turns, 2048, {first})
    assert first in result and "A-13" in result and other not in result
    full = chat_handoff.retain("x" * 500, result, [], 500, {first})
    assert len(full) <= 500 and first in full and "A-13" in full
    revised = chat_handoff.retain("Next handoff", result, [], 2048, set())
    assert "A-13" in revised and first not in revised
    changed_row = [{"role": "user", "content": "A-13;approved"},
                   {"role": "assistant", "content": "A-13;draft"}]
    assert chat_handoff.retain("Summary", "", changed_row, 2048, set()) == "Summary"


def test_last_skill_stays_verbatim_and_earlier_ones_are_summarized(studio):    # решение 14 спеки
    add_gateway(studio); cid = three_turns(studio); ms = messages(studio, cid)
    with_skill(ms[0]["id"], "РАННИЙ НАВЫК"); with_skill(ms[2]["id"], SKILL)
    studio.gw.chat_script = [["Итог"], ["Ответ-4"]]
    assert compact(studio, cid).status_code == 200
    prompt = studio.gw.chat_requests[-1]["messages"][1]["content"]
    assert "РАННИЙ НАВЫК" in prompt and SKILL not in prompt and "Вопрос-2" in prompt
    sse(turn(studio, cid, "Вопрос-4"))
    assert studio.gw.chat_requests[-1]["messages"][1]["content"] == (
        SKILL + "\n\n" + chat.SUMMARY_BLOCK.format("Итог") + "Вопрос-3")


def test_changing_a_summarized_message_resets_the_summary(studio):
    add_gateway(studio); cid = three_turns(studio); ms = messages(studio, cid)
    assert compact(studio, cid).status_code == 200                         # пересказаны ms[0]…ms[3]
    assert studio.c.delete(f"/api/chats/{cid}/turns/{ms[4]['id']}").status_code == 204   # ход после пересказа
    assert stored(cid)["summary"] is not None
    assert studio.c.delete(f"/api/chats/{cid}/turns/{ms[0]['id']}").status_code == 204   # ход внутри пересказа
    assert tuple(stored(cid)) == (None, None, None) and studio.c.get(f"/api/chats/{cid}").json()["summary"] is None
    # правка первого сообщения второго диалога — тоже сброс, и ход идёт без пересказа
    cid = three_turns(studio); ms = messages(studio, cid)
    assert compact(studio, cid).status_code == 200 and stored(cid)["summary"] is not None
    studio.gw.chat_script = [["Ответ-1б"]]
    assert sse(turn(studio, cid, "Вопрос-1 заново", edit={"id": ms[0]["id"], "last_id": ms[-1]["id"]}))[-1] == (
        "done", {"status": "done"})
    assert tuple(stored(cid)) == (None, None, None)
    assert r"<conversation-summary>\n" not in json.dumps(studio.gw.chat_requests[-1], ensure_ascii=False)


def test_compact_refusals(studio):
    add_gateway(studio); cid = new_chat(studio); sse(turn(studio, cid, "Один ход"))
    assert code(compact(studio, cid)) == (409, "nothing")
    assert studio.c.get(f"/api/chats/{cid}/summary").status_code == 404
    assert studio.c.get(f"/api/chats/{cid}/summary").json()["detail"]["code"] == "gone"
    # идёт ответ — busy
    studio.gw.chat_hold = True
    try:
        with studio.c.stream("POST", f"/api/chats/{cid}/turns", json={"text": "Второй"}) as r:
            events = events_of(r.iter_lines())
            assert next(events)[0] == "turn"
            assert next(d for e, d in events if e == "delta") == {"text": "Здрав"}
            assert code(compact(studio, cid)) == (409, "busy")
            studio.gw.chat_hold = False
            assert [e for e, _ in events if e != "ping"][-1] == "done"
    finally:
        studio.gw.chat_hold = False
    # шлюз ответил 503 — карта занята
    studio.gw.chat_error = (503, {"error": {"message": "busy"}})
    assert code(compact(studio, cid)) == (503, "card")
    studio.gw.chat_error = None
    assert stored(cid)["summary"] is None
    # прямое подключение — no_compact
    direct = add_connection(studio)
    other = new_chat(studio, connection_id=direct)
    state.DB.execute("INSERT INTO messages(id, chat_id, role, content, status, via, model, created)"
                     " VALUES ('u1', ?, 'user', 'a', 'done', 'browser', 'm', 1), ('a1', ?, 'assistant', 'b', 'done',"
                     " 'browser', 'm', 2), ('u2', ?, 'user', 'c', 'done', 'browser', 'm', 3)", (other, other, other))
    assert code(compact(studio, other)) == (409, "no_compact")
    # чужой диалог — 404
    make_user(studio, "bob"); signin(studio, "bob")
    assert code(compact(studio, cid)) == (404, "gone")


def test_compact_is_refused_for_a_cloud_role_when_cleaner_is_forced(studio):
    """Ход облачной роли srvllm при принудительном Cleaner — 409 `cleaner_forced`; «Сжать сейчас» тоже не уносит
    историю мимо Cleaner."""
    gw = add_gateway(studio)
    sections.set_models(owner_id(), "chat", gw, ["local-gemma-abl", "gpt-x"])
    cid = new_chat(studio, connection_id=gw, model="gpt-x")
    studio.gw.chat_script = [["Ответ-1"], ["Ответ-2"]]
    for text in ("Вопрос-1", "Вопрос-2"):
        assert sse(turn(studio, cid, text))[-1] == ("done", {"status": "done"})
    allow(*CLEANER_HOSTS)
    settings(studio, forced=True)
    sent = len(studio.gw.chat_requests)
    r = compact(studio, cid)
    assert code(r) == (409, "cleaner_forced") and r.json()["detail"]["message"] == cleaner_route.FORCED_SRVLLM
    assert code(turn(studio, cid, "Вопрос-3")) == (409, "cleaner_forced")                  # тот же допуск у хода
    assert len(studio.gw.chat_requests) == sent and stored(cid)["summary"] is None


def test_compact_asks_for_consent_when_a_transcript_goes_to_a_cloud_model(studio, fake_audio):
    """Расшифровка в истории и нелокальная модель без её ответа после вложения — ход 409 `external`, сжатие тоже;
    ответ этой модели (подтверждённый ход) снимает отказ."""
    gw = add_gateway(studio); tid = done_transcript(studio)
    studio.c.put(f"/api/sections/chat/links/{gw}", json={"models": ["local-gemma-abl", "gemma4-abl"]})
    studio.gw.models[1]["context_length"] = 131072                                     # окно модели известно
    cid = new_chat(studio, connection_id=gw, model="local-gemma-abl")
    a = from_transcript(studio, tid).json()
    studio.gw.chat_script = [["Ответ-1"], ["Ответ-2"], ["Ответ-3"], ["Итог"]]
    sse(turn(studio, cid, "Итоги?", attachment_ids=[a["id"]]))                         # локальная — без вопроса
    sse(turn(studio, cid, "Ещё?"))
    studio.c.patch(f"/api/chats/{cid}", json={"model": "gemma4-abl"})
    sent = len(studio.gw.chat_requests)
    r = compact(studio, cid)
    assert code(r) == (409, "external") and r.json()["detail"]["message"] == (
        "Расшифровка уйдёт во внешний сервис «srvllm» — подтвердите")
    assert len(studio.gw.chat_requests) == sent and stored(cid)["summary"] is None
    sse(turn(studio, cid, "Третий", external_ok=True))                                  # подтвердили ходом
    assert compact(studio, cid).status_code == 200 and stored(cid)["summary"] == "Итог"


def test_compact_rechecks_transcript_consent_after_waiting_for_the_window(studio, fake_audio, monkeypatch):
    gw = add_gateway(studio); tid = done_transcript(studio)
    studio.c.put(f"/api/sections/chat/links/{gw}", json={"models": ["local-gemma-abl", "gemma4-abl"]})
    cid = new_chat(studio, connection_id=gw, model="gemma4-abl")
    doc = from_transcript(studio, tid).json()
    sse(turn(studio, cid, "Первый", attachment_ids=[doc["id"]], external_ok=True))
    sse(turn(studio, cid, "Второй"))
    sent = len(studio.gw.chat_requests)

    async def window_after_the_history_changed(conn, model, *, sending=False):
        state.DB.execute("UPDATE messages SET model = 'local-gemma-abl' WHERE chat_id = ? AND role = 'assistant'", (cid,))
        return 131072

    monkeypatch.setattr(chat_context, "model_window", window_after_the_history_changed)
    assert code(compact(studio, cid)) == (409, "external")
    assert len(studio.gw.chat_requests) == sent and stored(cid)["summary"] is None


def test_compact_is_refused_once_the_shared_model_is_withdrawn(studio):
    """Общее подключение: модель снята из раздела для учёток — ход 422, сжатие тоже, без запроса к модели."""
    make_user(studio, "admin", is_admin=True); make_user(studio, "existing")
    signin(studio, "admin"); shared = add_models(studio)
    signin(studio, "existing")
    assert studio.c.put("/api/sections/chat/default", json={"connection_id": shared, "model": MODEL}).status_code == 200
    cid = new_chat(studio)
    for text in ("Вопрос-1", "Вопрос-2"):
        assert sse(turn(studio, cid, text))[-1] == ("done", {"status": "done"})
    signin(studio, "admin")
    assert studio.c.put(f"/api/admin/shared/sections/chat/links/{shared}", json={"models": []}).status_code == 200
    signin(studio, "existing")
    sent = len(studio.gw.chat_requests)
    assert compact(studio, cid).status_code == 422 and turn(studio, cid, "Вопрос-3").status_code == 422
    assert len(studio.gw.chat_requests) == sent and stored(cid)["summary"] is None


def test_skill_in_the_summary_head_stays_after_a_newer_skill(studio):
    """Решение 14 и п. 34: навык A пересказанной части стоит в шапке; новый навык B после границы шапку не меняет
    (начало запроса прежнее, текст A не теряется). Следующее сжатие с B внутри границы пересказывает A, B — в шапке."""
    add_gateway(studio); cid = three_turns(studio); ms = messages(studio, cid)
    with_skill(ms[2]["id"], "НАВЫК-A")
    studio.gw.chat_script = [["Итог-1"], ["Ответ-4"], ["Ответ-5"], ["Итог-2"]]
    assert compact(studio, cid).status_code == 200                         # пересказаны ms[0]…ms[3], A — в шапке
    sse(turn(studio, cid, "Вопрос-4"))
    first = studio.gw.chat_requests[-1]["messages"]
    assert first[1]["content"] == "НАВЫК-A\n\n" + chat.SUMMARY_BLOCK.format("Итог-1") + "Вопрос-3"
    ms = messages(studio, cid)
    with_skill(ms[6]["id"], "НАВЫК-B")                                     # «Вопрос-4» — вызван навык B
    sse(turn(studio, cid, "Вопрос-5"))
    second = studio.gw.chat_requests[-1]["messages"]
    dump = lambda value: json.dumps(value, ensure_ascii=False)             # noqa: E731
    assert dump(second[:3]) == dump(first[:3])                             # начало запроса не изменилось
    assert second[3]["content"].startswith("НАВЫК-B\n\n")
    assert compact(studio, cid).status_code == 200                         # граница — ответ на «Вопрос-4»
    prompt = studio.gw.chat_requests[-1]["messages"][1]["content"]
    assert "user: НАВЫК-A" in prompt and "НАВЫК-B" not in prompt and "Вопрос-4" in prompt
    head = chat.compose(cid, messages(studio, cid)[-2]["id"])[0]["content"]
    assert head.startswith("НАВЫК-B\n\n" + chat.SUMMARY_BLOCK.format("Итог-2")) and "НАВЫК-A" not in head


def used(att_id: str) -> int:
    return state.DB.execute("SELECT cleaner_used FROM attachments WHERE id = ?", (att_id,)).fetchone()[0]


def test_compact_through_cleaner_marks_the_attachments_as_cleaner_used(cleaner_gw):
    """«Сжать сейчас» через шлюз Cleaner отправляет историю с началами документов — вложения отмечаются
    `cleaner_used`, как ходом (откат, шаг 79)."""
    s, gw = cleaner_gw
    gw.models[0]["context_length"] = 131072; chat.LIMITS.clear()
    cid = routed_chat(s, gw)
    doc = attach(s, "отчёт.txt", "Квартальный отчёт.".encode(), "text/plain")
    sse(turn(s, cid, "Один", attachment_ids=[doc["id"]])); sse(turn(s, cid, "Два"))
    assert used(doc["id"]) == 1                                            # ход отметил
    state.DB.execute("UPDATE attachments SET cleaner_used = 0")             # отправлено до «Через Cleaner»
    r = compact(s, cid)
    assert r.status_code == 200, r.text
    assert used(doc["id"]) == 1 and stored(cid)["summary"] == "Привет из облака"


def test_compact_rejected_before_request_does_not_mark_cleaner_use(cleaner_gw, monkeypatch):
    s, gw = cleaner_gw
    gw.models[0]["context_length"] = 131072
    cid = routed_chat(s, gw)
    doc = attach(s, "отчёт.txt", "Квартальный отчёт.".encode(), "text/plain")
    sse(turn(s, cid, "Один", attachment_ids=[doc["id"]])); sse(turn(s, cid, "Два"))
    state.DB.execute("UPDATE attachments SET cleaner_used = 0")
    sent = len(gw.turns)
    monkeypatch.setattr(chat_summary_plan, "_summary_plan", lambda *args, **kwargs: None)
    assert code(compact(s, cid)) == (413, "context")
    assert used(doc["id"]) == 0 and len(gw.turns) == sent


def test_compact_without_cleaner_leaves_the_attachments_unmarked(studio):
    add_gateway(studio); cid = new_chat(studio)
    doc = attach(studio, "отчёт.txt", "Квартальный отчёт.".encode(), "text/plain")
    studio.gw.chat_script = [["Ответ-1"], ["Ответ-2"], ["Итог"]]
    sse(turn(studio, cid, "Один", attachment_ids=[doc["id"]])); sse(turn(studio, cid, "Два"))
    assert compact(studio, cid).status_code == 200 and used(doc["id"]) == 0
