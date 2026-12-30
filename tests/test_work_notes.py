"""Рабочие записи с общими источниками, поездками, публикацией и расписанием."""
from datetime import timedelta
import io
import zipfile

import cleaner_route
import db
import httpx
import push
import state
import web
import work_news
import work_notes
from conftest import erase_history, make_user, signin
from test_chat_projects import project
from test_knowledge import base, upload
from test_lock_policy import enable, expire

API = "/api/knowledge/work"
URL = "https://example.org/news.xml"


def add(s, kind, title, *, pid=None, share=False, **fields):
    body = {"note": {"kind": kind, "title": title, "status": "active", **fields}, "project_id": pid, "share": share}
    response = s.c.post(API + "/items", json=body)
    assert response.status_code == 201, response.text
    return API + "/items/" + response.json()["id"]


def test_upgrade_work_tables(before_step):
    conn = before_step(120)
    db.migrate(conn)
    conn.execute("INSERT INTO users(login,name,pw_hash,created) VALUES('u','u','-',0)")
    conn.execute("INSERT INTO work_items(id,user_id,kind,revision,changed,active) VALUES('i',1,'task',1,0,1)")
    conn.execute("INSERT INTO work_versions VALUES('i',1,0,X'00')")
    conn.execute("DELETE FROM users")
    assert not conn.execute("SELECT * FROM work_versions").fetchall()


def test_work_notes_follow_project_lock(studio):
    make_user(studio, "owner")
    signin(studio, "owner")
    path = add(studio, "meeting", "Встреча")
    enable(studio, ["chat"])
    expire(studio)
    assert studio.c.get(API).status_code == 423
    assert studio.c.get(path).status_code == 423
    assert studio.c.post(path + "/brief", json={}).status_code == 423


def test_brief_and_package_withdrawal(studio):
    make_user(studio, "owner")
    make_user(studio, "other")
    signin(studio, "owner")
    kb = base(studio)
    text = "Протокол встречи 2025-03-05\nИванов Иван и Петров Пётр. Казань.\nСрок до 2025-04-04 — Иванов: отчёт по Казани"
    doc = upload(studio, kb, "Протокол.txt", text)
    add(studio, "rider", "Казань", steps=[{"label": "Проверить рассадку"}])
    add(studio, "task", "Вернуться к договору", place="Казань")
    add(studio, "rule", "Командировки", trigger="trip", match="казань", steps=[{"label": "Подтвердить отель"}])
    path = add(studio, "trip", "Выезд", place="Казань", people="Иванов",
               steps=[{"label": "Протокол", "document": doc["id"]}])
    response = studio.c.post(path + "/brief", json={"bases": [kb], "query": "Иванов"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert {"Проверить рассадку", "Вернуться к договору", "Подтвердить отель"} <= set(data["proposed"])
    for group in ("matches", "meetings", "connections", "deadlines"):
        assert data["sources"][group][0]["id"] == doc["id"], (group, data)
    assert studio.c.post(path + "/package").status_code == 409
    note = studio.c.get(path).json()["note"]
    note["steps"][0]["done"] = True
    assert studio.c.put(path, json={"note": note, "revision": 1}).status_code == 200
    with zipfile.ZipFile(io.BytesIO(studio.c.post(path + "/package").content)) as z:
        assert z.read("1-Протокол.txt").decode() == text
    assert studio.c.delete(f"/api/knowledge/{kb}/documents/{doc['id']}").status_code == 204
    assert studio.c.post(path + "/package").status_code == 404
    signin(studio, "other")
    assert studio.c.get(path).status_code == 404
    assert studio.c.post(path + "/brief", json={}).status_code == 404
    assert studio.c.get(API).json()["items"] == []


def test_owner_versions_publish_revoke_then_clear(studio):
    make_user(studio, "owner")
    reader = make_user(studio, "reader")
    signin(studio, "owner")
    pid = project(studio, "Дорога")
    members = f"/api/chat-projects/{pid}/members"
    assert studio.c.post(members, json={"login": "reader", "role": "viewer"}).status_code == 201
    path = add(studio, "policy", "Инструкция", pid=pid, text="Черновик", status="draft")
    assert "Черновик".encode() not in state.DB.execute("SELECT body_enc FROM work_versions").fetchone()[0]
    signin(studio, "reader")
    assert studio.c.get(path).status_code == 404
    signin(studio, "owner")
    body = {"revision": 1, "project_id": pid, "share": True,
            "note": {"title": "Инструкция", "kind": "policy", "text": "Порядок", "status": "active"}}
    assert studio.c.put(path, json=body).status_code == 200
    assert studio.c.put(path, json=body).status_code == 409
    assert studio.c.get(path + "/versions/1").json()["text"] == "Черновик"
    signin(studio, "reader")
    assert studio.c.get(API).json()["items"][0]["shared"]
    assert studio.c.get(path).json()["note"]["text"] == "Порядок"
    assert studio.c.get(path + "/versions/1").status_code == 404
    assert studio.c.put(path, json=body).status_code == 404
    signin(studio, "owner")
    assert studio.c.delete(members + "/" + str(reader)).status_code == 204
    signin(studio, "reader")
    assert studio.c.get(path).status_code == 404
    signin(studio, "owner")
    assert erase_history(studio).status_code < 300
    assert not state.DB.execute("SELECT * FROM work_versions").fetchall()


def test_import_remind_postpone_complete(studio, monkeypatch):
    uid = make_user(studio, "owner")
    signin(studio, "owner")
    sent = []
    monkeypatch.setattr(push, "notify_later", lambda *args, **kwargs: sent.append(args))
    day = work_notes.local_now(uid).date()
    body = {"source": "calendar", "external_id": "123", "note": {"kind": "task", "title": "Договор",
            "day": str(day), "remind_before": 0, "status": "active"}}
    def send():
        return studio.c.post(API + "/events", json=body)
    event = send().json()
    assert not event["duplicate"]
    assert sent[0][2] == "chat?new=1&work=1&item=" + event["id"]
    assert send().json()["duplicate"]
    assert len(sent) == 1
    work_news.reminders()
    work_news.reminders()
    assert len(sent) == 2 and "Договор" not in str(sent)
    body["note"]["day"] = str(day + timedelta(days=2))
    assert send().status_code == 409
    body["revision"] = 1
    assert send().status_code == 200
    work_news.reminders()
    assert len(sent) == 2
    studio.clock[0] += 3 * 86400
    work_news.reminders()
    assert len(sent) == 3
    body["revision"] = 2
    body["note"]["status"] = "done"
    assert send().status_code == 200
    work_news.reminders()
    assert len(sent) == 3


def test_daily_sources_and_topic_respect_cleaner(studio, monkeypatch):
    make_user(studio, "owner")
    signin(studio, "owner")
    called = []
    async def fetch(url, *, feed):
        called.append(url)
        assert feed
        return (b"<rss><channel><item><title>Press</title><link>/story</link>"
                b"<description>New bridge. More trains.</description></item></channel></rss>", "application/rss+xml", None)
    monkeypatch.setattr(work_news.web_page, "_fetch", fetch)
    path = add(studio, "monitor", "trains", sources=[URL])
    studio.clock[0] += 86400
    studio.c.portal.call(work_news.tick)
    studio.c.portal.call(work_news.tick)
    assert called == [URL]
    result = studio.c.get(path + "/digests").json()["items"][0]
    assert result["stories"][0]["url"] == "https://example.org/story"
    assert "trains" in result["stories"][0]["summary"]
    studio.clock[0] += 86400
    studio.c.portal.call(work_news.tick)
    assert studio.c.get(path + "/digests").json()["items"][0]["stories"] == []
    monkeypatch.setattr(web, "ddgs_search", lambda q: {
        "provider": "ddgs", "results": [{"title": "Press", "url": URL, "snippet": "Trains."}]})
    reply = studio.c.post(API + "/research", json={"query": "transport"})
    assert reply.status_code == 200 and URL in reply.json()["text"]
    monkeypatch.setattr(cleaner_route, "web_only", lambda: True)
    assert studio.c.post(path + "/refresh").status_code == 409
    assert studio.c.post(API + "/research", json={"query": "transport"}).status_code == 409
    studio.clock[0] += 86400
    studio.c.portal.call(work_news.tick)
    assert called == [URL, URL]


def test_daily_topic_only_on_opt_in_and_partial_source_failure(studio, monkeypatch):
    make_user(studio, "owner")
    signin(studio, "owner")
    searches = []
    def search(topic):
        searches.append(topic)
        return {"provider": "ddgs", "results": [{"title": "Weather", "url": URL, "snippet": "Rain in town."}]}

    async def unavailable(*args, **kwargs):
        raise ValueError("unavailable")

    monkeypatch.setattr(web, "ddgs_search", search)
    monkeypatch.setattr(work_news.web_page, "_fetch", unavailable)
    page = add(studio, "monitor", "Rain", sources=[URL])
    assert studio.c.post(page + "/refresh").json()["failed"] == [URL]
    assert not searches
    page = add(studio, "monitor", "Rain", sources=[URL], search_topic=True, people="Private", place="Private")
    data = studio.c.post(page + "/refresh").json()
    assert searches == ["Rain"] and data["failed"] == [URL]
    assert data["stories"][0]["summary"] == "Rain in town."
    assert studio.c.post(page + "/refresh").json()["added"] == 0
    assert len(studio.c.get(page + "/digests").json()["items"]) == 1


def test_feed_does_not_follow_private_redirect_or_read_xml_entities(studio, monkeypatch):
    make_user(studio, "owner")
    signin(studio, "owner")
    urls = []
    async def addresses(host, port, *, public):
        assert public and port == 443
        if host != "example.org":
            raise ValueError("private")
        return ["93.184.216.34"]

    def response(request):
        urls.append(request.url.host)
        if request.url.path == "/news.xml":
            return httpx.Response(302, headers={"Location": "https://127.0.0.1/secret"})
        return httpx.Response(200, headers={"Content-Type": "application/atom+xml"},
                              stream=httpx.ByteStream(b'<!DOCTYPE feed [<!ENTITY x "data">]><feed>&x;</feed>'))

    client = httpx.AsyncClient
    monkeypatch.setattr(work_news.web_page, "addresses", addresses)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(response), **kw))
    sources = [URL, URL + "/atom"]
    path = add(studio, "monitor", "test", sources=sources)
    assert studio.c.post(path + "/refresh").json()["failed"] == sources
    assert urls == ["93.184.216.34", "93.184.216.34"]


def test_unsubscribe_during_feed_read_discards_late_result(studio, monkeypatch):
    make_user(studio, "owner")
    signin(studio, "owner")
    path = add(studio, "monitor", "News", sources=[URL])
    ident = path.rsplit("/", 1)[1]

    async def unsubscribe(url, topic):
        state.DB.execute("DELETE FROM work_items WHERE id=?", (ident,))
        return []

    monkeypatch.setattr(work_news, "source", unsubscribe)
    assert studio.c.post(path + "/refresh").status_code == 404
    assert not state.DB.execute("SELECT * FROM work_digests").fetchall()
    assert not work_news.RUNNING


def test_shared_preindexed_original_for_thirty_accounts(studio):
    make_user(studio, "admin", is_admin=True)
    members = [make_user(studio, f"reader{i}") for i in range(30)]
    make_user(studio, "outside")
    signin(studio, "admin")
    kb = studio.c.post("/api/admin/knowledge/bases", json={"name": "Планы"}).json()["id"]
    group = studio.c.post("/api/admin/groups", json={"name": "Рабочая группа"}).json()["id"]
    assert studio.c.put(f"/api/admin/groups/{group}/members", json={"user_ids": members}).is_success
    assert studio.c.put(f"/api/admin/knowledge/bases/{kb}/access", json={"groups": [group]}).is_success
    doc = upload(studio, kb, "план.txt", "Ремонт моста", prefix="/api/admin/knowledge/bases")
    path = "/api/knowledge/documents/" + doc["id"] + "/original"
    for i in range(30):
        signin(studio, f"reader{i}")
        assert studio.c.get(path).content.decode() == "Ремонт моста"
    signin(studio, "outside")
    assert studio.c.get(path).status_code == 404
