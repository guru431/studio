"""Сверка записей, доступа к фрагментам и каталога нескольких баз."""
from contextlib import closing
import sqlite3

from studio_native import core


def _store(api):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE knowledge_bases(id PRIMARY KEY, user_id, name, created);
            CREATE TABLE kb_documents(id PRIMARY KEY, kb_id, attachment_id, user_id, name, chars, state, created, deleted);
            CREATE TABLE kb_originals(doc_id, original, secrets, size);
            CREATE TABLE kb_chunks(id INTEGER PRIMARY KEY, doc_id, n, text, vector);
            CREATE TABLE kb_rules(kb_id, group_id);
            INSERT INTO kb_rules VALUES ('a',8), ('a',3), ('b',6), ('hidden',9);
            CREATE TABLE user_memory(id, user_id, text_enc, created);
            CREATE TABLE chat_project_memory(id, project_id, text_enc, created);
        """)
        source = {"model": "one"}

        def get_source():
            return source, None

        def index(doc, text, vectors):
            return api.knowledge_store_index(db, doc, text, (10, 2), vectors, get_source)

        ids = iter(("a", "b", "other"))
        options = 1, ids.__next__, str.strip, lambda: 10
        a = api.knowledge_create_base(db, None, "Первая ", *options)
        b = api.knowledge_create_base(db, 3, "вторая", *options)
        assert api.knowledge_create_base(db, 3, "нет места", *options) is None
        for n, base in enumerate(("a", "hidden", "b", "a", "a")):
            fields = f"doc-{n}", "описание документа", n, True
            assert api.knowledge_store_document(db, str(n), base, None, fields, (b"x", None, 1), index) == (2, True)
            assert api.knowledge_check_index(db, str(n), 10, 2)
        db.execute("UPDATE kb_documents SET deleted=1 WHERE id='4'")
        queries = []
        db.set_trace_callback(queries.append)
        visible = api.knowledge_catalog(db, [b, a], True)
        db.set_trace_callback(None)
        if api is core:
            assert len(queries) == 2  # Один запрос на документы всех баз и один на их правила.
        assert [d["id"] for d in visible[1]["documents"]] == ["0", "3"]
        assert visible[1]["groups"] == [3, 8]
        yield visible
        yield api.knowledge_catalog(db, [a], False)
        assert api.knowledge_catalog(db, [], True) == []
        query = "SELECT 1 FROM kb_documents WHERE id=? AND deleted IS NULL"
        assert api.knowledge_next_batch(db, "4", query, 2, get_source) is None
        batch = db, "0", query, 2, get_source
        old, rows, texts = api.knowledge_next_batch(*batch)
        assert len(texts) == 2
        vectors = [b"a", b"b"]
        source = {"model": "two"}
        assert api.knowledge_commit_batch(db, old, rows, vectors, get_source)
        assert not db.execute("SELECT id FROM kb_chunks WHERE vector IS NOT NULL").fetchone()
        assert api.knowledge_commit_batch(db, source, rows, vectors, get_source)
        assert api.knowledge_next_batch(*batch) is None
        yield api.knowledge_read_chunk(db, 3, "chat", "0", 2, lambda uid, ids: ids, (10, 2))
        assert api.knowledge_read_chunk(db, 3, "chat", "0", 1, lambda uid, ids: [], (10, 2)) is None
        assert api.knowledge_load_scope(db, 3, ["a", "b"], [], lambda uid, ids: ["a"]) == {
            "0": "doc-0", "3": "doc-3"}
        for project in (None, "proj"):
            handlers = (lambda: "m", lambda text: text.encode(), lambda: 17)
            assert api.chat_memory_save(db, 3, project, " ", (8, 1), handlers) is None
            assert api.chat_memory_save(db, 3, project, " a   b ", (8, 1), handlers) == "m"
            assert api.chat_memory_save(db, 3, project, "c", (8, 1), handlers) is False
        for table in ("kb_documents", "kb_chunks", "user_memory", "chat_project_memory"):
            yield [tuple(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]


def test_catalog_visibility_memory_and_source_replacement(golden):
    golden.check("_store", list(_store(core)))


def test_index_retries_pending_text_with_new_model_and_current_privacy():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE kb_documents(id PRIMARY KEY, chars, state);
            CREATE TABLE kb_chunks(id INTEGER PRIMARY KEY, doc_id, n, text, vector);
            INSERT INTO kb_documents VALUES ('doc', 4, 'queued');
            INSERT INTO kb_chunks VALUES (1, 'doc', 1, 'тема', NULL);
        """)
        query = "SELECT 1 FROM kb_documents WHERE id=? AND state='queued'"
        model = "old"
        checks = query, 2, lambda: ({"model": model}, None), lambda doc: model == "new"
        job = core.IndexBatches(db, "doc", 10, 2)
        assert job.advance(db, None, *checks) == (["тема"], False)
        model = "new"
        assert job.advance(db, [b"old"], *checks) == (["тема"], True)
        assert db.execute("SELECT vector FROM kb_chunks").fetchone()[0] is None
        assert job.advance(db, [b"new"], *checks) is None
        assert db.execute("SELECT vector FROM kb_chunks").fetchone()[0] == b"new"
        assert db.execute("SELECT state FROM kb_documents").fetchone()[0] == "ready"
