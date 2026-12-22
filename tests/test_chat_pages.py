"""Границы истории страницы и полный контекст модели."""
import json

import state
from conftest import T0, add_gateway
from test_chat import attach, new_chat, sse, turn


def test_pages_keep_turns_and_variants_when_an_answer_arrives(studio):
    add_gateway(studio)
    cid = new_chat(studio)
    url = f"/api/chats/{cid}"
    doc = attach(studio, "one.txt", b"first", "text/plain")
    sse(turn(studio, cid, "first", attachment_ids=[doc["id"]]))
    sse(turn(studio, cid, "second"))
    sse(turn(studio, cid, "third"))
    sse(turn(studio, cid, "", regenerate=True))
    state.DB.execute("UPDATE messages SET created = ? WHERE chat_id = ?", (T0, cid))
    state.DB.execute("UPDATE messages SET usage = ?, tools = ? WHERE chat_id = ? AND role = 'assistant'",
                     (json.dumps({"in": 3, "out": 2}), json.dumps([{"kind": "mcp", "tool": "test", "server": "s",
                                                                  "text": "hidden", "stamp": "secret"}]), cid))
    full = studio.c.get(url).json()
    assert "before" not in full and "prior" not in full
    last = studio.c.get(url, params={"limit": 1}).json()
    assert last["messages"] == full["messages"][-2:]
    assert len(last["messages"][1]["variants"]) == 2
    assert last["prior"]["count"] == 4 and last["prior"]["tokens"] == 10
    assert last["prior"]["names"] == ["one.txt"] and last["file_count"] == 1
    assert "hidden" not in str(last) and "secret" not in str(last)
    cursor = last["before"]
    assert cursor == last["messages"][0]["id"]
    # Одно время у всех строк. Новая запись в конце не сдвигает курсор.
    state.DB.execute("INSERT INTO messages(id, chat_id, role, content, status, via, model, created)"
                     " VALUES ('new', ?, 'user', 'fourth', 'done', 'server', 'm', ?)", (cid, T0))
    read = last["messages"]
    while cursor:
        earlier = studio.c.get(url, params={"limit": 2, "before": cursor}).json()
        assert set(earlier) == {"before", "messages"}
        assert 0 < len(earlier["messages"]) <= 2
        read = earlier["messages"] + read
        cursor = earlier["before"]
    assert read == full["messages"]
    assert read[0]["attachments"][0]["name"] == "one.txt"
    refresh = studio.c.get(url, params={"limit": 1, "since": read[2]["id"]}).json()
    assert refresh["messages"][:-1] == full["messages"][2:] and refresh["messages"][-1]["id"] == "new"


def test_page_cursor_is_scoped_to_the_dialog(studio):
    add_gateway(studio)
    first, other = new_chat(studio), new_chat(studio)
    sse(turn(studio, first))
    user, answer = studio.c.get(f"/api/chats/{first}").json()["messages"]
    for cid, mid in [(other, user["id"]), (first, answer["id"]), (first, "missing")]:
        assert studio.c.get(f"/api/chats/{cid}", params={"limit": 12, "before": mid}).status_code == 404
    for params in [{"limit": 0}, {"limit": 101}, {"before": user["id"]},
                   {"limit": 12, "before": user["id"], "since": user["id"]}]:
        assert studio.c.get(f"/api/chats/{first}", params=params).status_code == 422
    assert studio.c.get(f"/api/chats/{other}?limit=12").json()["messages"] == []
