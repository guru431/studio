"""Список диалогов «Чата» (спека 2026-11-25, п. 23): метки «идёт ответ» и «не прочитано» (`chat_list.marks`),
закрепление (`PATCH {pinned}`) и отметка взгляда на диалог (`POST /api/chats/{id}/seen`)."""
import pathlib
import re

import chat
import chat_pending
import state
from conftest import add_connection, add_gateway, make_user, signin
from test_chat import chat_streams, events_of, new_chat, sse, turn, wait
from test_chat_pending import answer, pause_on


def test_list_marks_busy_unread_and_pinned(studio, no_pings):
    gateway = add_gateway(studio)
    a, b = new_chat(studio, connection_id=gateway), new_chat(studio, connection_id=gateway)
    cloud = add_connection(studio)
    direct = new_chat(studio, connection_id=cloud, model="local-gemma-abl")
    assert turn(studio, direct, "Привет").json()["assistant_message_id"]        # ответ читает вкладка браузера

    def row(cid):
        return next(i for i in studio.c.get("/api/chats").json()["items"] if i["id"] == cid)

    assert (row(a)["busy"], row(a)["unread"], row(a)["pinned"]) == (False, False, False)
    assert row(a)["last_message_at"] is None
    studio.clock[0] += 1                                                       # ответ позже создания диалога
    studio.gw.chat_hold = True
    with studio.c.stream("POST", f"/api/chats/{a}/turns", json={"text": "Привет"}) as r:
        events = events_of(r.iter_lines())
        next(events)
        next(d for e, d in events if e == "delta")
        assert (row(a)["busy"], row(a)["unread"], row(b)["busy"]) == (True, False, False)
        stream = chat_streams()[0]
    studio.gw.chat_hold = False
    wait(studio, stream)
    assert (row(a)["busy"], row(a)["unread"]) == (False, True)                 # ответ кончился, диалог не открывали
    last_message = row(a)["last_message_at"]
    assert last_message is not None
    assert studio.c.post(f"/api/chats/{a}/seen").status_code == 204 and row(a)["unread"] is False
    state.DB.execute("UPDATE chats SET seen = NULL, updated = updated + 10 WHERE id = ?", (a,))
    assert row(a)["unread"] is False                                           # диалог до шага 82
    assert row(a)["last_message_at"] == last_message < row(a)["updated"]
    pinned = studio.c.patch(f"/api/chats/{b}", json={"pinned": True})
    assert pinned.json()["pinned"] is True and row(b)["pinned"] is True
    assert studio.c.patch(f"/api/chats/{b}", json={"title": "Имя"}).json()["pinned"] is True   # прочая правка не снимает
    assert studio.c.get(f"/api/chats/{b}").json()["chat"]["pinned"] is True
    assert (row(direct)["busy"], row(direct)["unread"]) == (True, False)       # прямое: streaming с живым alive_at
    studio.clock[0] += chat.ALIVE_SEC + 1
    assert (row(direct)["busy"], row(direct)["unread"]) == (False, False)      # брошен
    assert studio.c.patch(f"/api/chats/{b}", json={"pinned": False}).json()["pinned"] is False
    make_user(studio, "friend")
    studio.c.cookies.clear()
    signin(studio, "friend")                                                   # чужой диалог — 404 обоим маршрутам
    seen, patched = studio.c.post(f"/api/chats/{a}/seen"), studio.c.patch(f"/api/chats/{b}", json={"pinned": True})
    assert [seen.status_code, patched.status_code] == [404, 404] and seen.json()["detail"]["code"] == "gone"


def test_seen_of_a_trashed_chat_is_gone(studio):
    add_gateway(studio)
    cid = new_chat(studio)
    assert studio.c.delete(f"/api/chats/{cid}").status_code == 204
    r = studio.c.post(f"/api/chats/{cid}/seen")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "gone"


def test_waiting_badge_remains_after_reading_and_clears_after_answer(studio):
    add_gateway(studio)
    cid = new_chat(studio)
    studio.clock[0] += 1
    shown = pause_on(studio, cid, "ask_user", question="Какой вариант выбрать?", options=["Первый", "Второй"])

    def flags():
        item = studio.c.get("/api/chats").json()["items"][0]
        return item["asking"], item["busy"], item["unread"]

    assert flags() == (True, False, False)
    assert studio.c.post(f"/api/chats/{cid}/seen").status_code == 204
    assert flags() == (True, False, False)
    studio.clock[0] += 1
    sse(answer(studio, cid, shown["id"], "answer", "Первый"))
    assert flags() == (False, False, True)

    pause_on(studio, cid, "ask_user", question="Продолжить?", options=["Да", "Нет"])
    studio.clock[0] += chat_pending.PENDING_TTL_SEC + 1
    assert flags()[0] is False


def test_every_chat_insert_names_the_seen_column():
    """В ядре и эталоне каждый новый диалог получает `seen`. Без него диалог никогда
    не станет непрочитанным. Значение NULL сохраняется только у старых записей."""
    found = []
    app = pathlib.Path(chat.__file__).parent
    native = app / "studio_native"
    sources = [*app.glob("*.py"), *native.glob("reference*.py"), *(native / "src").rglob("*.rs")]
    for path in sorted(sources):
        if path.name == "db_migrations.py":
            continue
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+chats\b(\s*\(([^)]*)\))?", text, re.I):
            columns = re.split(r"[\s,\"']+", match.group(2) or "")
            found.append((path.name, "seen" in columns))
    assert {pathlib.Path(name).suffix for name, _ in found} == {".rs", ".py"}, found
    assert all(ok for _, ok in found), found
