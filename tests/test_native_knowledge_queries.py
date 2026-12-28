"""Область поиска, сроки и подготовка записи в БД «Знаний»."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_only_permitted_knowledge_bases_and_own_attachments():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE knowledge_bases(id, user_id, deleted, created);
            CREATE TABLE kb_rules(kb_id, group_id);
            CREATE TABLE access_group_members(user_id, group_id);
            CREATE TABLE kb_documents(id, name, deleted, user_id, kb_id, attachment_id);
            INSERT INTO knowledge_bases VALUES ('mine',1,NULL,5),('gone',1,1,1),('other',2,NULL,0),
                ('shared',NULL,NULL,3),('allowed',NULL,NULL,1),('blocked',NULL,NULL,2);
            INSERT INTO kb_rules VALUES ('allowed',9),('blocked',8);
            INSERT INTO access_group_members VALUES (1,9),(2,8);
            INSERT INTO kb_documents VALUES ('own','Личный',NULL,1,'mine',NULL),
                ('accessible','Открытый',NULL,NULL,'allowed',NULL),('gone','Удалён',1,1,'mine',NULL),
                ('a1','Своя',NULL,1,NULL,'one'),('a2','Чужая',NULL,2,NULL,'two');
        """)
        ids = ["other", "mine", "blocked", "allowed", "gone", "shared", "x' OR 1=1 --"]
        for admin in (True, False):
            for mode in ("any", "all", "visible"):
                args = (1, admin, mode, ids)
                q = core.knowledge_bases_query(*args)
                assert q == reference.knowledge_bases_query(*args)
                assert ids[-1] not in q[0]
                rows = db.execute(*q).fetchall()
                if mode == "all":
                    assert [r[0] for r in rows] == ["mine", "allowed", *(["blocked"] if admin else []), "shared"]
                if mode == "visible":
                    assert {r[0] for r in rows} == ({"mine", "allowed", "shared"} | ({"blocked"} if admin else set()))
        args = (1, ["mine", "allowed"], ("one", "two"))
        query = core.knowledge_scope_query(*args)
        assert query == reference.knowledge_scope_query(*args)
        assert dict(db.execute(*query)) == {"own": "Личный", "accessible": "Открытый", "a1": "Своя"}
        assert core.knowledge_scope_query(1, [], ()) == ("", [])


def test_deadline_mark_filter_and_private_scope():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE kb_completed(user_id, doc_id, item)")
        for shared, done in ((False, True), (True, True), (True, False), (False, False)):
            args = (1, "doc", "key", shared, done)
            query = core.deadline_query(*args)
            assert query == reference.deadline_query(*args)
            db.execute(*query)
            for uid in (1, 2):
                query = core.deadline_lookup(uid, "deadlines", shared)
                assert query == reference.deadline_lookup(uid, "deadlines", shared)
                assert db.execute(*query).fetchall() == ([("doc", "key")] if done and (uid == 1 or shared) else [])
    assert core.deadline_lookup(1, "person", True) is None
    cache = {}
    result = core.lookup_finish({"items": [{"id": n, "key": "x"} for n in range(3)]}, "deadlines", False, cache, 2)
    assert not result["may_mark_shared"] and list(cache) == [(1, "x"), (2, "x")]


def test_search_ids_groups_and_limits():
    for match in ("", '"договор"*'):
        args = (match, {"a": 1, "Книга": 2}, 30)
        assert core.knowledge_search_queries(*args) == reference.knowledge_search_queries(*args)
    opts = SimpleNamespace(document_id="", recent=True, limit=2)
    assert core.knowledge_filter(opts, {"a": 1, "b": 2}, {"b": "date"}, 9) == ({"b": 2}, 9, 2)
    opts.document_id = "a"
    with pytest.raises(ValueError):
        core.knowledge_filter(opts, {"a": 1}, {}, 9)
    for module in (reference, core):
        assert module.knowledge_groups("k", [3, 1, 3], lambda ids: [(3,), (1,)]) == ([1, 3], [("k", 1), ("k", 3)])
        assert module.knowledge_groups("k", None, None) == ([], [])
        with pytest.raises(ValueError, match="такой группы нет"):
            module.knowledge_groups("k", [5], lambda ids: [])
        with pytest.raises(ValueError, match="хотя бы одну"):
            module.knowledge_groups("k", [], None)
        assert module.knowledge_chat_bases("c", ["b", "a", "b"]) == (["b", "a"], [("c", "b"), ("c", "a")])
        assert module.knowledge_hit_ids([SimpleNamespace(doc_id=i) for i in ("b", "a", "b")]) == ["b", "a"]
        assert module.knowledge_reference("имя:" + "a"*64, 1) == ("имя", "a"*64)
        assert module.knowledge_reference("имя:" + "a"*64, 0) is None
        assert module.knowledge_full("a", "текст", (0,))["masked"]
        assert module.knowledge_reveal(["a", 9], 1) == {"value": "a", "seconds": 120}
        for n in (-1, 0, 2, 2**120):
            assert module.knowledge_reveal(["a", 9], n) is None
        limits = (1, 5, 7)
        for usage, exceeded in (((0, 4, 4), False), ((1, 0, 0), True), ((0, 5, 4), True), ((0, 4, 5), True)):
            assert module.knowledge_quota(usage, limits, "🙂", b"xx", b"1") is exceeded
