"""Граница Python/Rust, совместимость ключей с уже сохранёнными карточками и сводками."""
from hashlib import sha256
import json
import sqlite3

from fastapi import HTTPException
import pytest

from conftest import make_user, signin
from studio_native import core
from test_work_notes import API, URL, add
import state
import work_news
import work_notes


def test_summary_chooses_by_focus_then_frequency_in_source_order():
    text = "Соседняя строка.\nБерёза у дома!  Ещё строка. Береза: об этом доме интересное."
    assert core.work_summary(text, "БЕРЕЗА") == "Берёза у дома! Береза: об этом доме интересное."
    assert core.work_summary("a?\nb? c! d.", "") == "a? b?"
    assert core.work_summary("Ärger! Für Straße. Für Straße! Другой текст.", "STRASSE") == "Für Straße. Für Straße!"
    assert core.work_summary("🙂" * 800, "") == "🙂" * 650


def test_atom_feed_preserves_alternate_link_and_filters_entries():
    item = """<entry><link href="../новость"/><link rel="self" href="/private"/>
        <title> Про &amp;amp; планы </title>
        <content>&lt;b&gt;мост&lt;/b&gt;    &amp;amp; пути</content>
        <updated>2024-12-01</updated></entry>"""
    raw = ('<feed xmlns="urn:atom">' + item * 43 + "</feed>").encode()
    news = work_news.parse(raw, "application/atom+xml", None, URL, "новости")
    assert len(news) == 40
    assert news[0] == {"title": "Про & планы", "summary": "мост & пути",
                       "url": "https://example.org/новость", "published": "2024-12-01"}


def test_saved_ascii_json_keys_and_repeated_news(studio, monkeypatch):
    uid = make_user(studio, "owner")
    signin(studio, "owner")
    source = ["Встречи", "№7🙂"]
    event = {"source": source[0], "external_id": source[1], "note": {"kind": "note", "title": "Текст"}}
    created = studio.c.post(API + "/events", json=event).json()
    key = sha256(json.dumps(source).encode()).hexdigest()
    assert state.DB.execute("SELECT id FROM work_items WHERE user_id=? AND event_key=?", (uid, key)).fetchone()[0] == created["id"]
    assert studio.c.post(API + "/events", json=event).json()["duplicate"]
    path = add(studio, "monitor", "Планы", sources=[URL], match="береза")
    hit = {"url": URL, "title": "Берёза🙂", "summary": "№7", "published": ""}
    missed = dict(hit, title="Планы")

    async def read(url, topic):
        return [hit, missed, dict(reversed(list(hit.items())))]

    monkeypatch.setattr(work_news, "source", read)
    result = studio.c.post(path + "/refresh").json()
    assert result["added"] == 1
    assert result["stories"] == [dict(hit, source=URL)]
    assert result["seen"] == [sha256(json.dumps(hit, sort_keys=True).encode()).hexdigest()]
    assert studio.c.post(path + "/refresh").json()["added"] == 0
    studio.clock[0] += 86400
    assert studio.c.post(path + "/refresh").json()["stories"] == []


def test_failed_history_insert_rolls_back_current_revision(studio):
    uid = make_user(studio, "owner")
    signin(studio, "owner")
    ident = add(studio, "note", "Старая").rsplit("/", 1)[1]
    state.DB.execute("""CREATE TEMP TRIGGER reject_update BEFORE INSERT ON work_versions
                     BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
    body = work_notes.Save(note=work_notes.Note(kind="note", title="Новая"), revision=1)
    with pytest.raises(sqlite3.IntegrityError, match="rejected"):
        work_notes.save(uid, body, ident)
    assert not state.DB.in_transaction
    item = work_notes.store(uid).item(ident, history=True)
    assert item["note"]["title"] == "Старая" and item["revision"] == 1
    assert len(item["history"]) == 1


def test_package_checks_material_size_and_revision(studio):
    uid = make_user(studio, "owner")
    signin(studio, "owner")
    note = work_notes.Note(kind="trip", title="Выезд", material="m", steps=[
        {"label": "Пропуск", "document": "skip", "exception": "выдан"},
        {"label": "Билет", "done": True, "document": "d"}])
    plan = core.WorkPackage(note.model_dump(mode="json"), HTTPException)
    assert plan.files == [(1, "m"), (3, "d")]
    with pytest.raises(HTTPException) as exc:
        plan.member(1, "m", 6, 5, 10, HTTPException)
    assert exc.value.status_code == 413
    assert plan.member(1, "m:/путь", 6, 4, 10, HTTPException) == "1-m__путь"
    assert plan.checklist().decode("utf-8-sig").endswith("1. Выезд — 1-m__путь\n2. Пропуск — выдан\n3. Билет")
    ident = add(studio, "trip", "Выезд").rsplit("/", 1)[1]
    checked = set()
    work = work_notes.store(uid)
    plan.verify(work, {"id": ident, "revision": 1}, lambda user, doc: checked.add((user, doc)))
    assert checked == {(uid, "d"), (uid, "m")}
    with pytest.raises(HTTPException) as exc:
        plan.verify(work, {"id": ident, "revision": 2}, None)
    assert exc.value.status_code == 409
