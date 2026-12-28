"""Контракты диалогов на независимых копиях схемы Studio."""
from contextlib import closing
from types import SimpleNamespace

import pytest

import db
from studio_native import core, reference


@pytest.fixture(params=[reference] if core is reference else [reference, core])
def engine(request):
    return request.param


@pytest.fixture
def database(schema_db):
    with closing(db.connect(":memory:")) as conn:
        conn.deserialize(schema_db)
        conn.executemany("INSERT INTO users(id, login, name, pw_hash, created) VALUES (?, ?, ?, 'hash', 1)",
                         [(7, "owner", "Owner"), (8, "member", "Member")])
        yield conn


def test_creation_and_browser_retry_are_scoped_to_the_same_chat(engine, database):
    body = SimpleNamespace(sampling=None, thinking=None, mcp_model_sid=None)
    engine.dialog_create(database, 7, "c", "inbox-7", (None, "model"), body, 23)
    assert engine.dialog_current(database, "c", 7)["seen"] == 23
    assert engine.dialog_current(database, "c", 8) is None
    database.execute("INSERT INTO messages(id, chat_id, role, content, status, via, created)"
                     " VALUES ('a','c','assistant','answer','done','browser',24)")
    answer = SimpleNamespace(content="answer", status="done")
    assert engine.dialog_browser_status(database, "c", "a", answer) == "saved"
    assert engine.dialog_browser_status(database, "elsewhere", "a", answer) is None
    answer.content = "changed"
    assert engine.dialog_browser_status(database, "c", "a", answer) == "conflict"
    assert engine.dialog_browser_heartbeat(database, 28, "a", "c") == 0
    assert engine.dialog_remove_empty(database, "c") == 0


def test_membership_revocation_and_private_memory(engine, database):
    engine.dialog_project_create(database, "p", 7, ("name", "", "", True), 1)
    assert engine.dialog_project_recipient(database, 7, " MEMBER ") == 8
    assert engine.dialog_project_recipient(database, 7, "owner") is None
    assert engine.dialog_project_grant(database, "p", 8, "editor", None) == 1
    assert engine.dialog_project_grant(database, "p", 8, "viewer", 10) == 0
    assert not engine.library_memory_enabled(database, 8, "p")
    assert engine.library_memory_enabled(database, 7, "p")
    assert engine.dialog_project_revoke(database, "p", 8) == 1
    assert engine.dialog_project_role(database, "viewer", "p", 8) == 0


def test_excerpts_preserve_attachment_order_empty_docs_and_chunk_limits(engine, database):
    for item in ("a", "b", "c", "d"):
        engine.dialog_add_upload(database, 7, item, ("document", item, item), "雪", 1, False)
        database.execute("INSERT INTO kb_documents(id, attachment_id, user_id, name, state, created)"
                         " VALUES (?, ?, 7, ?, 'ready', 1)", (item, item, item))
    database.execute("UPDATE kb_documents SET deleted = 2 WHERE id = 'c'")
    database.executemany("INSERT INTO kb_chunks(doc_id,n,text) VALUES (?,?,?)",
                         [("b", 2, "β"), ("a", 1, "а"), ("b", 3, "skip"), ("b", 1, "one"), ("c", 1, "hidden")])
    ids = ["d", "b", "missing", "a", "c", "b"]
    statements = []
    database.set_trace_callback(statements.append)
    heads = engine.knowledge_attachment_heads(database, ids, 2)
    assert list(heads) == ["d", "b", "a"]
    assert heads == {"d": "", "b": "[кусок 1]\none\n\n[кусок 2]\nβ", "a": "[кусок 1]\nа"}
    if engine is not reference:
        assert len(statements) == 1


def test_ticket_rechecks_source_and_recipient(engine):
    session = SimpleNamespace(uid=7, sid=3, stamp=b"abc")
    item = {"enabled": True, "secret_enc": session.stamp}
    encoded = engine.mcp_create_ticket(session, "photo", "file", ("file", "имя"), (str.encode, str.upper), lambda: 10)

    def read(uid=7, section="photo", now=30):
        return engine.mcp_read_ticket(uid, section, encoded, "file", (lambda: now, 20),
                                      (bytes.decode, str.upper), lambda *_: item)

    assert read() == (item, ["file", "имя"])
    for change in ({"uid": 8}, {"section": "audio"}, {"now": 31}):
        with pytest.raises(ValueError):
            read(**change)
    item["secret_enc"] = b"changed"
    with pytest.raises(ValueError):
        read()


def test_cleaner_purge_throttles_all_rows_of_one_address_only(engine, database):
    database.executemany("INSERT INTO cleaner_deletions(id,user_id,remote_id,base_url,token_enc,queued)"
                         " VALUES (?,7,'remote',?,X'61',?)", [("a", "first", 1), ("b", "first", 2), ("c", "other", 3)])
    plan = engine.CleanerPurge(2, 60, 3600, 86400)

    def now():
        return 10

    a, b, c = plan.pending(database, now, 10)
    token, _, headers = plan.prepare(database, a, bytes.decode, ValueError, now)
    assert headers == {"Authorization": "Bearer a"}
    assert plan.complete(database, a, token, 429, now, None) is None
    assert plan.prepare(database, b, bytes.decode, ValueError, now) is None
    token, _, _ = plan.prepare(database, c, bytes.decode, ValueError, now)
    assert plan.complete(database, c, token, 204, now, None) is None
    assert list(map(tuple, database.execute("SELECT id,retry_at FROM cleaner_deletions ORDER BY id"))) == [
        ("a", 3610), ("b", 3610)]


def test_webui_file_guard_rechecks_session_and_certificate(engine, database):
    database.execute("INSERT INTO owui_accounts(id,user_id,label,base_url,who_enc,secret_enc,created)"
                     " VALUES (3,7,'test','https://example.test',X'00',X'00',1)")
    acc = SimpleNamespace(id=3, user_id=7, base_url="https://example.test", cert_pem=None, state="ok")

    def live(digest, uid, scopes):
        return digest == "live" and uid == 7 and scopes == {"owui"}

    assert engine.owui_file_live(database, acc, "live", live)
    assert not engine.owui_file_live(database, acc, "revoked", live)
    engine.owui_cert_set(database, "changed", 3, 7)
    assert not engine.owui_file_live(database, acc, "live", live)
    assert engine.owui_checked_body(SimpleNamespace(content=b"null", status_code=200), (bool, type(None))) == (None,)
    assert engine.owui_checked_body(SimpleNamespace(content=b"[]", status_code=200), (bool, type(None))) is None


def test_project_reads_and_pdf_limits(engine, tmp_path):
    source = tmp_path / "пример.pdf"
    raw = b"%PDF-" + b"X" * 1019
    source.write_bytes(raw)
    engine.dialog_archive_check([source])
    assert engine.dialog_file_read(source, 5) == b"%PDF-"
    assert engine.dialog_file_read(source, None) == raw
    assert engine.dialog_pdf_result(source, 0, len(raw)) == raw
    with pytest.raises(ValueError):
        engine.dialog_pdf_result(source, 0, len(raw) - 1)
    with pytest.raises(ValueError):
        engine.dialog_pdf_result(source, 1, len(raw))
    with pytest.raises(FileNotFoundError):
        engine.dialog_archive_check([source, tmp_path / "missing"])


def test_scan_and_cleaner_turns_do_not_request_excerpts(engine):
    released = []
    knowledge = SimpleNamespace(big_attachments=lambda chat: {chat: "doc"}, release=released.append)
    source = 7, "chat", "last"
    budget = 1000, 3.0, 0, 100
    handlers = knowledge, None, None, None
    assert engine.turn_context_plan(source, (None, "model", True), ("", ["scan"], []),
                                    budget, handlers, None) == (set(), False, [], {}, None)
    messages = [{"role": "user", "content": "question"}]
    api = (lambda *args: messages), (lambda conn: 0), None
    target = SimpleNamespace(cleaner=True), "model", False
    assert engine.turn_context_plan(source, target, ("", [], []), budget, handlers, api) == (
        set(), False, messages, {}, None)
    assert released == [{"chat": "doc"}]


def test_table_offer_requires_an_unprotected_independent_turn(engine):
    task = SimpleNamespace(estimating=True, pending_table=True)
    assert engine.dialog_tables_offered(None, task, 4096)
    for fields in ({"protected": True}, {"part": 0}, {"conn": SimpleNamespace(routed=True)},
                   {"conn": SimpleNamespace(cleaner=True)}):
        guarded = SimpleNamespace(**vars(task), **fields)
        assert not engine.dialog_tables_offered(None, guarded, 4096)
        assert engine.dialog_table_sources(None, guarded, 4096) == {}
        assert engine.dialog_table_call(None, guarded, {"filename": "table.tsv"}, 4096, 4096) is None


def test_mcp_model_selection_rejects_bad_updates_without_overwriting(engine, database):
    database.execute("INSERT INTO mcp_servers(id,user_id,name,url,secret_enc)"
                     " VALUES (3,7,'test','https://example.test',X'00')")
    assert engine.mcp_choose_models(database, 3, "photo", ["studio", "studio"], 50)
    assert not engine.mcp_choose_models(database, 3, "photo", ["auto"], 50)
    assert engine.mcp_model_selection(database, 3, "photo") == ["studio"]
    assert engine.mcp_choose_models(database, 3, "photo", None, 50)
    assert engine.mcp_model_selection(database, 3, "photo") is None


def test_history_queries_share_transaction_and_exclude_discarded_turns(engine, database):
    database.execute("INSERT INTO chats(id,user_id,created,updated) VALUES ('c',7,1,1)")
    database.executemany("INSERT INTO messages(id,chat_id,role,content,status,via,created,unchosen)"
                         " VALUES (?,'c',?,'text','done','server',2,?)",
                         [("question", "user", 0), ("old", "assistant", 1), ("new", "assistant", 0)])
    assert [row["id"] for row in engine.dialog_messages_in_order(database, "c", False)] == ["question", "new"]
    database.execute("INSERT INTO attachments(id,user_id,message_id,kind,name,media_id,created)"
                     " VALUES ('doc',7,'question','document','file','file',1)")
    assert engine.dialog_message_files(database, "c", []) == {}
    assert engine.dialog_message_files(database, "c", None)["question"][0]["id"] == "doc"
    assert engine.dialog_pending_scans(database, 7, "c", [{"id": "a", "kind": "document"}], None, ("doc",),
                                       lambda uid, ids: (uid, ids)) == (7, ["a"])
    with pytest.raises(ValueError):
        with engine.WriteTransaction(database, False):
            def read(uid, chat):
                return engine.dialog_current(database, chat, uid)

            assert engine.dialog_apply_patch(database, 7, "c", {"title": "updated"}, read)["title"] == "updated"
            engine.dialog_apply_patch(database, 7, "c", {"user_id": 8}, read)
    assert engine.dialog_current(database, "c", 7)["title"] is None


def test_vector_lookup_uses_only_visible_bases_and_declines_missing_source(engine, database):
    database.executemany("INSERT INTO knowledge_bases(id,user_id,name,created) VALUES (?,?,'name',1)",
                         [("mine", 7), ("other", 8), ("common", None)])
    ids = ["other", "mine", "common", "mine"]
    assert engine.knowledge_visible_ids(database, 7, False, ids) == ["mine", "common"]
    assert engine.knowledge_visible_ids(database, 7, True, ids) == ["mine", "common"]
    assert engine.knowledge_available(database, 7, False, "c")
    queries = "SELECT 1", "SELECT 7, X'0000803F' UNION ALL SELECT 8, X'00000000'", []
    assert engine.knowledge_vector_key(database, "question", queries, {}, True, lambda **_: None) is None
    assert engine.knowledge_vector_key(database, "question", queries, {}, True, lambda **_: True) == (
        "vector", "question", True)
    assert engine.knowledge_vector_matches(database, bytes.fromhex("0000803F"), queries, 1) == [7]


def test_mcp_rechecks_protection_at_transport_boundary(engine):
    chat = {"protected_used": False}
    tools = SimpleNamespace(protected=set(), reached=set(), _check_call=lambda *_: ({"protected": True}, chat))
    invocation = SimpleNamespace(sid=5), "lookup", {}, False
    step = {}
    assert engine.mcp_invocation_ready(tools, invocation, {}, bool, None)
    assert tools.protected == {5} and not tools.reached
    chat["protected_used"] = True
    assert not engine.mcp_invocation_ready(tools, invocation, {"url": "https://example.test"}, bool, step)
    assert not tools.reached and not step
    assert engine.mcp_invocation_ready(tools, invocation, {}, bool, step)
    assert tools.reached == {5} and step == {"sid": 5}
