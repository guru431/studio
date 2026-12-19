"""Библиотека навыков (`skills.py`, спека 2026-11-25-studio-skills-status-local-models, п. 1, 4–6): типовой набор на
двух языках, посев один раз языком страницы с переносом своих быстрых действий «Агентов», область, пределы, порядок,
только свои навыки, умолчания администратора — только новым учёткам, история, выгрузка и журнал."""
import io
import json
import logging
import zipfile

import pytest
from fastapi import HTTPException

import code_actions
import skills
import state
from conftest import erase_history, make_user, signin

QUICK = ["close-journals", "audit", "critics", "find-frustrations", "check-functionality", "suggest-features",
         "update-project-docs"]
KEYS = ["spec", "split", "queue", "acceptance", *QUICK, "parts", "minutes"]
ANY = {"check-functionality": ["FINDINGS.md", "IDEAS.md"], "suggest-features": ["Git", "IDEAS.md"],
       "update-project-docs": ["AGENTS.md", "CLAUDE.md", "README.md", "README.ru.md", "docs/screenshots/"],
       "spec": ["tasks/todo/", "tasks/index.md", "NeedInfo", "Todo"], "split": ["tasks/todo/"], "parts": ["todo_write",
       "ask_user", "run_part", "7"], "queue": ["tasks/index.md", "Todo", "NeedInfo", "Errors", "Done", "tasks/done/", "git add"]}
RU = {"spec": ["финализируй", "вариант", "рекоменд"], "queue": ["подзадач", "коммит", "новый чат"], "split": ["Цель",
      "Владение", "Зависимости", "Критерии приёмки", "Команда проверки", "Ограничения"],
      "acceptance": ["прошло", "не прошло", "неприменимо"], "minutes": ["Решения", "Поручения", "Открытые вопросы"]}
EN = {"spec": ["finalize", "option", "recommend"], "queue": ["subtask", "commit", "new chat"], "split": ["Goal",
      "Ownership", "Dependencies", "Acceptance criteria", "Check command", "Constraints"],
      "acceptance": ["passed", "failed", "not applicable"], "minutes": ["Decisions", "Action items", "Open questions"]}
RU_NAMES = [b.name for b in skills.BUILTIN["ru"]]
EN_NAMES = [b.name for b in skills.BUILTIN["en"]]
BASE = {"name": "Навык", "text": "текст навыка", "scope": "agents"}


def names(items) -> list:
    return [i["name"] for i in items]


def listed(studio, path="/api/skills") -> list:
    response = studio.c.get(path)
    assert response.status_code == 200, response.text
    return response.json()["items"]


def count(uid: int) -> int:
    return state.DB.execute("SELECT COUNT(*) FROM skills WHERE user_id = ?", (uid,)).fetchone()[0]


def test_builtin_set_has_required_skills_and_content():
    for lang, words in (("ru", RU), ("en", EN)):
        items = {b.key: b for b in skills.BUILTIN[lang]}
        assert list(items) == KEYS and all(skills.KEY.fullmatch(k) for k in KEYS)
        assert {k: b.scope for k, b in items.items()} == {**dict.fromkeys(KEYS[:-2], "agents"), "parts": "chat", "minutes": "chat"}
        assert [k for k in KEYS if items[k].quick] == QUICK == list(skills.QUICK_KEYS)
        assert [k for k in KEYS if items[k].parts] == ["parts"]
        assert all(0 < len(b.name) <= 80 and 0 < len(b.description) <= 200 and 0 < len(b.text) <= 100_000 for b in items.values())
        assert [(k, w) for k in KEYS for w in ANY.get(k, []) + words.get(k, []) if w not in items[k].text] == []
    ru = {b.key: b for b in skills.BUILTIN["ru"]}
    assert [(ru[k].name, ru[k].text) for k in skills.QUICK_KEYS] == [(a["title"], a["text"]) for a in code_actions.DEFAULTS]
    assert [ru[k].name for k in QUICK[3:]] == [
        "Найти негатив", "Проверить функциональность", "Предложить новые функции", "Обновить README и правила"]
    assert ru["find-frustrations"].text == (
        "Найди вещи, которые точно разочаровали бы меня как пользователя или вызвали негатив если бы я начал использовать это прямо сейчас.\n"
        "Всё найденное занеси в соответствующие файлы - FINDINGS.md и IDEAS.md")
    assert [b.name for b in skills.BUILTIN["en"] if b.quick] == [
        "Resolve issues and ideas", "Deep project audit", "Independent critics",
        "Find user frustrations", "Check functionality", "Suggest new features", "Update README and agent rules"]
    # описание — одна фраза одной строкой; тексты проходят те же проверки, что и навык из настроек
    for lang in skills.LANGS:
        for b in skills.BUILTIN[lang]:
            skills.SkillIn(name=b.name, description=b.description, text=b.text, scope=b.scope, quick=b.quick, parts=b.parts)


def test_create_and_reorder_seed_an_unseeded_library(studio):
    first = make_user(studio, "first"); signin(studio, "first")
    assert state.DB.execute("SELECT skills_seeded FROM users WHERE id = ?", (first,)).fetchone()[0] is None
    assert studio.c.post("/api/skills?lang=en", json=BASE).status_code == 201     # свой навык не отнимает умолчания
    assert state.DB.execute("SELECT skills_seeded FROM users WHERE id = ?", (first,)).fetchone()[0] is not None
    assert names(listed(studio)) == EN_NAMES + ["Навык"] and count(first) == len(KEYS) + 1
    second = make_user(studio, "second"); signin(studio, "second")
    assert studio.c.put("/api/skills/order", json={"ids": []}).status_code == 409   # список устарел, но посев состоялся
    assert state.DB.execute("SELECT skills_seeded FROM users WHERE id = ?", (second,)).fetchone()[0] is not None
    assert count(second) == len(KEYS) and names(listed(studio)) == RU_NAMES


def test_first_list_seeds_once_in_page_language(env, schema_db, request):
    env.db_path.write_bytes(schema_db)       # настоящий первый запуск без готовых умолчаний
    studio = request.getfixturevalue("studio")
    uid = make_user(studio, "owner"); signin(studio, "owner")
    assert state.DB.execute("SELECT skills_seeded FROM users WHERE id = ?", (uid,)).fetchone()[0] is None
    items = listed(studio, "/api/skills?lang=ru")
    assert [i["origin"] for i in items] == KEYS and names(items) == RU_NAMES
    assert state.DB.execute("SELECT skills_seeded FROM users WHERE id = ?", (uid,)).fetchone()[0] is not None
    again = listed(studio, "/api/skills?lang=en")                    # засеяна — язык страницы её не меняет
    assert [i["id"] for i in again] == [i["id"] for i in items] and names(again) == RU_NAMES
    assert count(uid) == len(KEYS)
    # встроенный набор в умолчаниях — один раз на базу: повторный старт службы не дублирует
    assert state.DB.execute("SELECT COUNT(*) FROM skill_defaults").fetchone()[0] == 2 * len(KEYS)
    skills.seed_defaults()
    assert state.DB.execute("SELECT COUNT(*) FROM skill_defaults").fetchone()[0] == 2 * len(KEYS)
    assert studio.c.get("/api/skills?lang=de").status_code == 422
    assert studio.c.get("/api/skills?scope=x").status_code == 422
    english = make_user(studio, "english")
    assert names(skills.list_for(english, "en")) == EN_NAMES


def test_upgrade_adds_only_new_buttons_once_and_keeps_personal_choices(studio):
    # До обновления в обоих языках было три кнопки. Язык страницы может с тех пор измениться.
    state.DB.execute("UPDATE settings SET value = '1' WHERE key = ?", (skills.SEEDED,))
    state.DB.executemany("DELETE FROM skill_defaults WHERE builtin = ?", [(k,) for k in QUICK[3:]])
    ru, en, edited, empty = [make_user(studio, name) for name in ("russian", "english", "edited", "empty")]
    original = skills.list_for(ru, "ru")
    skills.list_for(en, "en")
    audit = next(s for s in skills.list_for(edited, "ru") if s["origin"] == "audit")
    skills.replace(edited, audit["id"], skills.SkillIn(name=audit["name"], text="Свой текст", scope="agents", quick=True))
    for s in skills.list_for(empty, "en"):
        if s["quick"]:
            skills.delete(empty, s["id"])
    before = skills.list_for(edited, "ru"), skills.list_for(empty, "en")
    state.DB.execute("DELETE FROM skill_defaults WHERE lang = 'ru' AND builtin = 'spec'")
    state.DB.execute("UPDATE skill_defaults SET text = 'Правка' WHERE lang = 'ru' AND builtin = 'audit'")

    skills.seed_defaults()
    assert skills.list_for(ru, "ru")[:len(original)] == original
    for uid, lang, page in ((ru, "ru", "en"), (en, "en", "ru")):
        quick = [s for s in skills.list_for(uid, page) if s["quick"]]
        assert [s["origin"] for s in quick] == QUICK
        assert [skills.get(uid, s["id"])["text"] for s in quick] == [b.text for b in skills.BUILTIN[lang] if b.quick]
        skills.delete(uid, quick[-1]["id"])
    assert skills.list_for(edited, "ru")[:len(before[0])] == before[0]
    assert [s["origin"] for s in skills.list_for(edited, "ru") if s["quick"]] == QUICK
    assert skills.list_for(empty, "en") == before[1]
    defaults = {s["builtin"]: s for s in skills.defaults("ru")}
    assert "spec" not in defaults and defaults["audit"]["text"] == "Правка"
    assert [s["origin"] for s in skills.list_for(make_user(studio, "fresh"), "ru") if s["quick"]] == QUICK
    assert [s["origin"] for s in skills.add_defaults(edited, "ru") if s["quick"]] == QUICK
    assert skills.get(edited, audit["id"])["text"] == "Свой текст"
    skills.delete_default(defaults[QUICK[-1]]["id"])
    skills.seed_defaults()
    assert [s["origin"] for s in skills.list_for(en, "en") if s["quick"]] == QUICK[:-1]
    assert [s["builtin"] for s in skills.defaults("ru") if s["quick"]] == QUICK[:-1]


def test_upgrade_repairs_triples_skipped_in_version_two(studio):
    legacy, edited, removed = [make_user(studio, name) for name in ("legacy", "edited", "removed")]
    saved = [dict(a) for a in code_actions.DEFAULTS[:3]]
    saved[1]["text"] = "Мой аудит"
    state.DB.execute("UPDATE users SET code_quick_actions = ? WHERE id = ?", (json.dumps(saved), legacy))
    for uid in (legacy, edited, removed):
        for s in skills.list_for(uid, "en" if uid == edited else "ru"):
            if s["origin"] in QUICK[3:]:
                skills.delete(uid, s["id"])
    old = [s for s in skills.list_for(legacy, "ru") if s["quick"]]
    order = [s["id"] for s in skills.list_for(edited, "en")][::-1]
    skills.reorder(edited, order)
    state.DB.execute("UPDATE settings SET value = '2' WHERE key = ?", (skills.SEEDED,))
    skills.seed_defaults()
    buttons = [s for s in skills.list_for(legacy, "ru") if s["quick"]]
    assert buttons[:3] == old and [s["origin"] for s in buttons[3:]] == QUICK[3:]
    assert skills.get(legacy, buttons[1]["id"])["text"] == "Мой аудит"
    english = [s for s in skills.list_for(edited, "ru") if s["quick"]]
    assert [s["origin"] for s in english] == QUICK[:3][::-1] + QUICK[3:]
    assert english[-1]["name"] == "Update README and agent rules"
    # У неизменённой тройки в версии 2 уже были новые кнопки, пользователь их удалил.
    assert [s["origin"] for s in skills.list_for(removed, "ru") if s["quick"]] == QUICK[:3]
    skills.delete(legacy, buttons[-1]["id"])
    skills.seed_defaults()
    assert [s for s in skills.list_for(legacy, "ru") if s["quick"]] == buttons[:-1]


def test_upgrade_from_six_buttons_adds_only_project_docs_once(studio):
    state.DB.execute("UPDATE settings SET value = '3' WHERE key = ?", (skills.SEEDED,))
    state.DB.execute("DELETE FROM skill_defaults WHERE builtin = ?", (QUICK[-1],))
    ru, en, reduced = [make_user(studio, name) for name in ("russian", "english", "reduced")]
    original = skills.list_for(ru, "ru")
    items = skills.list_for(en, "en")
    audit = next(s for s in items if s["origin"] == "audit")
    skills.replace(en, audit["id"], skills.SkillIn(name="My audit", text="Custom", scope="agents", quick=True))
    custom = skills.reorder(en, [s["id"] for s in reversed(items)])
    extra = make_user(studio, "extra")
    skills.create(extra, skills.SkillIn(name="Моя кнопка", text="Задание", scope="agents", quick=True))
    extended = skills.list_for(extra, "ru")
    for s in skills.list_for(reduced, "ru"):
        if s["origin"] in QUICK[3:]:
            skills.delete(reduced, s["id"])
    short = skills.list_for(reduced, "ru")
    state.DB.execute("DELETE FROM skill_defaults WHERE lang = 'ru' AND builtin = 'suggest-features'")

    skills.seed_defaults()
    for uid, lang, before in ((ru, "ru", original), (en, "en", custom), (extra, "ru", extended)):
        after = skills.list_for(uid, "ru")
        assert after[:-1] == before
        last = after[-1]
        expected = next(b for b in skills.BUILTIN[lang] if b.key == QUICK[-1])
        assert last["origin"] == QUICK[-1] and last["quick"] and last["scope"] == "agents"
        assert skills.get(uid, last["id"])["text"] == expected.text
        assert [s["builtin"] for s in skills.defaults(lang)].count(QUICK[-1]) == 1
        skills.delete(uid, last["id"])
    assert skills.get(en, audit["id"])["text"] == "Custom"
    assert skills.list_for(reduced, "ru") == short
    assert "suggest-features" not in {s["builtin"] for s in skills.defaults("ru")}
    skills.seed_defaults()
    assert skills.list_for(ru, "ru") == original and skills.list_for(en, "en") == custom
    assert [s["origin"] for s in skills.add_defaults(en, "en") if s["quick"]] == QUICK[:-1][::-1] + QUICK[-1:]


def test_scope_filter_and_text_only_by_id(studio):
    make_user(studio, "owner"); signin(studio, "owner")
    chat = listed(studio, "/api/skills?scope=chat")
    agents = listed(studio, "/api/skills?scope=agents")
    assert [i["origin"] for i in chat] == ["parts", "minutes"] and [i["origin"] for i in agents] == KEYS[:-2]
    item = chat[0]
    assert set(item) == {"id", "name", "description", "scope", "quick", "parts", "origin"}
    assert item["parts"] is True and item["quick"] is False
    by_id = studio.c.get(f"/api/skills/{item['id']}").json()
    assert "text" in by_id and by_id["text"] == skills.BUILTIN["ru"][-2].text
    assert {k: v for k, v in by_id.items() if k != "text"} == item
    both = studio.c.post("/api/skills", json={**BASE, "scope": "both"}).json()
    assert both["id"] in [i["id"] for i in listed(studio, "/api/skills?scope=chat")]
    assert both["id"] in [i["id"] for i in listed(studio, "/api/skills?scope=agents")]
    assert len(listed(studio)) == len(KEYS) + 1


def test_own_quick_actions_become_skills_once(studio):
    uid = make_user(studio, "owner"); signin(studio, "owner")
    custom = {"title": "Моё", "text": "Мой текст"}
    saved = [custom, code_actions.DEFAULTS[1], code_actions.LEGACY_VIDEO_ACTION]
    state.DB.execute("UPDATE users SET code_quick_actions = ? WHERE id = ?", (json.dumps(saved), uid))  # прежний код
    quick = [s for s in listed(studio, "/api/skills?scope=agents") if s["quick"]]
    assert [(s["name"], s["origin"]) for s in quick] == [("Моё", None), ("Глубокий аудит проекта", "audit")]
    assert all(s["scope"] == "agents" and s["description"] == "" for s in quick)
    assert skills.get(uid, quick[0]["id"])["text"] == "Мой текст"
    assert names(listed(studio))[:2] == ["Моё", "Глубокий аудит проекта"] and len(listed(studio)) == 2 + 6
    assert json.loads(state.DB.execute("SELECT code_quick_actions FROM users").fetchone()[0])[0] == custom     # не стёрт
    # перенос один раз: удалённый перенесённый навык следующее чтение не возвращает
    assert studio.c.delete(f"/api/skills/{quick[0]['id']}").status_code == 204
    assert "Моё" not in names(listed(studio))
    added = studio.c.post("/api/skills/defaults").json()["items"]   # вернулись только недостающие
    assert sorted(s["origin"] for s in added if s["quick"] and s["origin"]) == sorted(QUICK)
    assert len(added) == len(KEYS) and "Моё" not in names(added)


def test_legacy_defaults_and_an_extra_user_button_get_missing_actions(studio):
    uid = make_user(studio, "mixed")
    saved = [*code_actions.DEFAULTS[:3], {"title": "Свой", "text": "Текст"}]
    state.DB.execute("UPDATE users SET code_quick_actions = ? WHERE id = ?", (json.dumps(saved), uid))
    quick = [s for s in skills.list_for(uid, "ru") if s["quick"]]
    assert [s["origin"] for s in quick if s["origin"]] == QUICK
    assert [s["name"] for s in quick if not s["origin"]] == ["Свой"]


def test_unseeded_and_empty_quick_actions(studio):
    make_user(studio, "owner"); signin(studio, "owner")
    quick = [s for s in listed(studio, "/api/skills?scope=agents") if s["quick"]]
    assert [s["name"] for s in quick] == [a["title"] for a in code_actions.DEFAULTS]
    legacy = make_user(studio, "legacy")
    state.DB.execute("UPDATE users SET code_quick_actions = ? WHERE id = ?",
                     (json.dumps(code_actions.DEFAULTS[:6]), legacy))
    assert [s["origin"] for s in skills.list_for(legacy, "ru") if s["quick"]] == QUICK
    empty = make_user(studio, "empty")
    state.DB.execute("UPDATE users SET code_quick_actions = '[]' WHERE id = ?", (empty,))
    signin(studio, "empty")
    items = listed(studio)
    assert [s for s in items if s["quick"]] == [] and len(items) == 6


def test_create_replace_reorder_delete_and_limits(studio):
    uid = make_user(studio, "owner"); signin(studio, "owner")
    for body in ({**BASE, "name": "x" * 81}, {**BASE, "name": "две\nстроки"}, {**BASE, "description": "d" * 201},
                 {**BASE, "description": "две\nстроки"}, {**BASE, "text": "t" * 100_001}, {**BASE, "name": ""},
                 {**BASE, "name": "   "}, {**BASE, "text": ""}, {**BASE, "text": " \n "}, {**BASE, "text": "nul\x00"},
                 {**BASE, "scope": "all"},
                 {**BASE, "extra": 1}, {"name": "x", "text": "t"}, {**BASE, "quick": "maybe"}):
        r = studio.c.post("/api/skills", json=body)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "input", body
    assert listed(studio) and count(uid) == len(KEYS)
    big = studio.c.post("/api/skills", json={"name": "x" * 80, "description": "d" * 200, "text": "t" * 100_000,
                                             "scope": "both", "quick": True, "parts": True})
    assert big.status_code == 201
    created = big.json()
    assert created["quick"] is True and created["parts"] is True and created["origin"] is None
    assert len(created["text"]) == 100_000
    # PUT — навык целиком: неприсланные поля — умолчания; текст — как введён (быстрое действие уходит слово в слово)
    exact = "  новый текст\n\n"
    put = studio.c.put(f"/api/skills/{created['id']}", json={"name": " Новое ", "text": exact, "scope": "chat"})
    assert put.status_code == 200
    assert put.json() == {"id": created["id"], "name": "Новое", "description": "", "text": exact, "scope": "chat",
                          "quick": False, "parts": False, "origin": None}
    bad = studio.c.put(f"/api/skills/{created['id']}", json={"name": "Без текста", "scope": "chat"})
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "input"
    # порядок — перестановка всех своих id
    ids = [i["id"] for i in listed(studio)]
    order = studio.c.put("/api/skills/order", json={"ids": ids[::-1]})
    assert order.status_code == 200 and [i["id"] for i in order.json()["items"]] == ids[::-1]
    assert [i["id"] for i in listed(studio)] == ids[::-1]
    for wrong in (ids[1:], ids + ["foreign"], ids[:-1] + ["foreign"], ids[:-1] + ids[:1]):
        r = studio.c.put("/api/skills/order", json={"ids": wrong})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "order"
    assert [i["id"] for i in listed(studio)] == ids[::-1]
    assert studio.c.delete(f"/api/skills/{created['id']}").status_code == 204
    gone = studio.c.delete(f"/api/skills/{created['id']}")
    assert gone.status_code == 404 and gone.json()["detail"]["code"] == "gone"
    # предел учётки — 100
    while count(uid) < skills.MAX_SKILLS:
        skills.create(uid, skills.SkillIn(name="r", text="t", scope="chat"))
    full = studio.c.post("/api/skills", json=BASE)
    assert full.status_code == 422 and full.json()["detail"]["code"] == "skills"
    # «Добавить умолчания» не выходит за предел: место одно — недостающих умолчаний два
    seeded = [i for i in listed(studio) if i["origin"] is not None][:2]
    for item in seeded:
        assert studio.c.delete(f"/api/skills/{item['id']}").status_code == 204
    skills.create(uid, skills.SkillIn(name="r", text="t", scope="chat"))
    assert studio.c.post("/api/skills/defaults").status_code == 200
    assert count(uid) == skills.MAX_SKILLS


def test_foreign_skill_is_404_and_admin_sees_only_defaults(studio):
    bob = make_user(studio, "bob")
    theirs = skills.create(bob, skills.SkillIn(name="Чужой", text="чужой текст", scope="chat"))
    admin = make_user(studio, "admin", is_admin=True); signin(studio, "admin")
    for method in ("GET", "DELETE"):
        r = studio.c.request(method, f"/api/skills/{theirs['id']}")
        assert r.status_code == 404 and r.json()["detail"]["code"] == "gone", method
    r = studio.c.put(f"/api/skills/{theirs['id']}", json=BASE)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "gone"
    assert theirs["id"] not in [i["id"] for i in listed(studio)]
    assert studio.c.put("/api/skills/order", json={"ids": [theirs["id"]]}).status_code == 409
    with pytest.raises(HTTPException) as refused:
        skills.get(admin, theirs["id"])
    assert refused.value.status_code == 404
    assert skills.get(bob, theirs["id"])["text"] == "чужой текст"
    defaults = listed(studio, "/api/admin/skills?lang=ru")
    assert [i["builtin"] for i in defaults] == KEYS and {i["lang"] for i in defaults} == {"ru"}
    assert {"lang", "builtin", "position", "text", "scope", "quick", "parts"} <= set(defaults[0])
    every = listed(studio, "/api/admin/skills")
    assert len(every) == 2 * len(KEYS) and "Чужой" not in names(every) and "чужой текст" not in json.dumps(every, ensure_ascii=False)
    signin(studio, "bob")
    assert studio.c.get("/api/admin/skills").status_code == 403
    assert studio.c.post("/api/admin/skills", json={**BASE, "lang": "ru"}).status_code == 403
    assert studio.c.put(f"/api/admin/skills/{defaults[0]['id']}", json=BASE).status_code == 403
    assert studio.c.delete(f"/api/admin/skills/{defaults[0]['id']}").status_code == 403


def test_admin_defaults_reach_new_accounts_only(studio):
    old = make_user(studio, "old")
    before = skills.list_for(old, "ru")
    make_user(studio, "admin", is_admin=True); signin(studio, "admin")
    defaults = listed(studio, "/api/admin/skills?lang=ru")
    audit = next(i for i in defaults if i["builtin"] == "audit")
    minutes = next(i for i in defaults if i["builtin"] == "minutes")
    response = studio.c.post("/api/admin/skills", json={"lang": "ru", "name": "Свой набор", "description": "о своём",
                                                        "text": "текст набора", "scope": "both", "parts": True})
    assert response.status_code == 201
    created = response.json()
    assert created["builtin"] is None and created["lang"] == "ru" and created["parts"] is True
    assert studio.c.post("/api/admin/skills", json={**BASE, "lang": "de"}).status_code == 422
    patched = studio.c.put(f"/api/admin/skills/{audit['id']}", json={"name": audit["name"], "text": "новый текст аудита",
                                                                    "scope": "agents", "quick": True})
    assert patched.status_code == 200 and patched.json()["text"] == "новый текст аудита"
    assert patched.json()["builtin"] == "audit" and patched.json()["description"] == ""
    assert studio.c.put(f"/api/admin/skills/{audit['id']}", json={"name": "x"}).status_code == 422
    assert studio.c.delete(f"/api/admin/skills/{minutes['id']}").status_code == 204
    assert studio.c.delete(f"/api/admin/skills/{minutes['id']}").status_code == 404
    assert names(listed(studio, "/api/admin/skills?lang=en")) == EN_NAMES
    assert skills.list_for(old, "ru") == before                     # библиотека прежней учётки не изменилась
    fresh = make_user(studio, "fresh")
    seeded = skills.list_for(fresh, "ru")
    assert names(seeded) == [*RU_NAMES[:-1], "Свой набор"]
    assert seeded[-1]["origin"] == f"default-{created['id']}"
    assert skills.get(fresh, seeded[5]["id"])["text"] == "новый текст аудита"
    # удалённое администратором встроенное умолчание повторный старт службы не возвращает
    skills.seed_defaults()
    assert "Протокол встречи" not in names(skills.defaults("ru"))


def test_history_wipe_keeps_skills_and_takeout_contains_them(studio):
    bob = make_user(studio, "bob")
    skills.create(bob, skills.SkillIn(name="Чужой", text="чужой текст", scope="chat"))
    uid = make_user(studio, "owner"); signin(studio, "owner")
    assert len(listed(studio)) == len(KEYS)
    assert erase_history(studio).status_code == 200
    assert len(listed(studio)) == len(KEYS) and count(uid) == len(KEYS)
    mine = studio.c.post("/api/skills", json={"name": "Мой", "description": "о моём", "text": "мой текст",
                                              "scope": "agents", "quick": True}).json()
    r = studio.c.post("/api/me/export", json={"sections": ["photo"]})
    assert r.status_code == 200, r.text
    z = studio.c.get(f"/api/me/export/{r.json()['id']}")
    settings = json.loads(zipfile.ZipFile(io.BytesIO(z.content)).read("settings.json"))
    assert [s["origin"] for s in settings["skills"]] == [*KEYS, None]
    assert settings["skills"][0]["text"] == skills.BUILTIN["ru"][0].text
    row = state.DB.execute("SELECT updated FROM skills WHERE id = ?", (mine["id"],)).fetchone()
    assert settings["skills"][-1] == {"id": mine["id"], "origin": None, "name": "Мой", "description": "о моём",
                                      "text": "мой текст", "scope": "agents", "quick": 1, "parts": 0, "position": len(KEYS),
                                      "updated": row["updated"]}
    assert "чужой текст" not in json.dumps(settings, ensure_ascii=False)


def test_skill_text_is_not_logged(studio, caplog):
    caplog.set_level(logging.INFO, logger="studio")
    make_user(studio, "admin", is_admin=True); signin(studio, "admin")
    state.DB.execute("UPDATE users SET code_quick_actions = ?",
                     ('[{"title": "secret-quick", "text": "secret-quick-text"}]',))
    listed(studio)
    skill = studio.c.post("/api/skills", json={"name": "secret-name", "description": "secret-description",
                                               "text": "secret-text", "scope": "both"}).json()
    studio.c.put(f"/api/skills/{skill['id']}", json={"name": "secret-renamed", "text": "secret-edited", "scope": "chat"})
    refused = studio.c.post("/api/skills", json={"name": "secret\nbad", "text": "secret-refused", "scope": "chat"})
    assert refused.status_code == 422
    studio.c.put("/api/skills/order", json={"ids": [i["id"] for i in listed(studio)]})
    studio.c.delete(f"/api/skills/{skill['id']}")
    studio.c.post("/api/skills/defaults")
    did = studio.c.post("/api/admin/skills", json={"lang": "en", "name": "secret-default", "text": "secret-d",
                                                   "scope": "chat"}).json()["id"]
    studio.c.put(f"/api/admin/skills/{did}", json={"name": "secret-default", "text": "secret-d2", "scope": "chat"})
    studio.c.delete(f"/api/admin/skills/{did}")
    assert skill["id"][:8] in caplog.text
    assert "secret" not in caplog.text and "Подготовить ТЗ" not in caplog.text and "tasks/" not in caplog.text
