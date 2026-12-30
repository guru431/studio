"""Контракты допуска MCP, неизменность каталога и выбор документов между ожиданиями."""
from contextlib import closing
from datetime import date
import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest

from studio_native import core


def test_protected_addresses_have_word_boundaries_and_path_exceptions():
    cases = (
        ("abc+1.2://x", "İ://x", "xn--abc", "//x.local", "www.x", "abc.co.zz", "x.zz:١٢",
         "x.zz/", "книга.рф", "a.Kz", "x.语言", "x.рф.", "x.com..", "١.2.3.4", "[::1]", "::ffff:192.0.2.1",
         "2001:db8::1.word", "::ffff:01.2.3.4", "\ud800example.org", "\u0345x.com", "a" * 63 + ".org"),
        ("app.py:31", "path/example.org", "x.zz:123456", "x.zz/2", "x.zz//", "x.zz/ ", "x.рф_",
         "v1.2.3.4", "11.12.13.14.15", "1.2.3.1234", "example.zz.title", "x.com-item", "-xn--test",
         "путь\\имя.рф", "_::1", "2001:db8::1g", "app.py:42x.zz/", "a" * 64 + ".org"),
    )
    for expected, values in zip((True, False), cases):
        for value in values:
            assert core.argument_url({"args": [{value: ["x"]}]}) is expected, ascii(value)


def test_catalog_stamp_and_review_preserve_sorted_ascii_storage():
    catalog = core.catalog_inventory([{"name": "поиск", "description": "🙂", "inputSchema": {"z": 2, "a": 0}}])
    canonical = json.dumps(catalog, separators=(",", ":"), sort_keys=True)
    endpoint = core.mcp_cipher_stamp(b"example")
    assert endpoint == core.mcp_cipher_stamp("example") == hashlib.sha256(b"example").hexdigest()
    with pytest.raises(UnicodeDecodeError):
        core.mcp_cipher_stamp(b"\xff")
    payload = json.dumps([catalog, endpoint, {}], separators=(",", ":"), sort_keys=True)
    assert core.mcp_catalog_version(catalog, endpoint, {}) == hashlib.sha256(payload.encode()).hexdigest()
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE mcp_catalog_reviews(server_id PRIMARY KEY, approved, observed)")
        assert core.mcp_observe_catalog(db, 3, catalog)
        assert not core.mcp_observe_catalog(db, 3, catalog)
        core.mcp_approve_catalog(db, 3, catalog)
        assert db.execute("SELECT * FROM mcp_catalog_reviews").fetchone() == (3, canonical, canonical)


def test_discovery_uses_selected_order_and_limits_and_keeps_turns_separate():
    class Tools(core.McpTools):
        def _allowed_source(self, item, chat):
            return item["id"] != 3

        @staticmethod
        def _list(session, wait):
            return session, wait

    tools = Tools(1, "chat", iter([2, 1, 3]), explicit=[1])
    other = Tools(1, "chat", [])
    limits = 128, 1000, 4000, 24, 64
    servers = lambda uid, *, enabled_only: [{"id": n} for n in (1, 2, 3)]
    lookups = None, None, lambda conn: True, servers
    setup = (lambda item, *, uid: item["id"]), (lambda raw: ({1: {"off"}}, {})), "upload"
    chat = {"mcp_tools_off": "{}", "web": 1, "protected_used": 1}
    items, planned, selection, bounds = core.mcp_discovery_plan(tools, chat, None, limits, lookups, setup, (60, 5))
    assert [row["id"] for row in items] == tools.sessions == [2, 1]
    assert planned == [(2, 5), (1, 60)] and bounds == (128, 4000, 24, 64)
    assert selection == ({1: {"off"}}, {}, "upload", False)
    tools.reached.add(1)
    assert other.sessions == [] and other.reached == set()


def test_adoption_rolls_back_before_launching_the_indexer():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE kb_documents(id, attachment_id, user_id, name, chars, state, created, deleted)")
        calls = []

        def index(*args):
            assert db.in_transaction
            raise RuntimeError("index")

        args = db, 1, "attachment", ("one.txt", "a", True)
        providers = lambda: SimpleNamespace(hex="doc"), lambda: 10
        kick = lambda: calls.append(db.in_transaction)
        with pytest.raises(RuntimeError, match="index"):
            core.knowledge_adopt(*args, (*providers, index, kick))
        assert not db.in_transaction and not db.execute("SELECT * FROM kb_documents").fetchall()
        assert core.knowledge_adopt(*args, (*providers, lambda *args: True, kick)) == ("doc", True)
        assert core.knowledge_adopt(*args, (*providers, index, kick)) == ("doc", False)
        assert calls == [False]


def test_upload_rejects_empty_or_oversized_streams_before_reading_the_name():
    from fastapi import HTTPException
    from urllib.parse import unquote

    request = SimpleNamespace(headers={"x-studio-name": "a%20b"})
    checked = []
    with pytest.raises(HTTPException) as rejection:
        core.KnowledgeUpload({"content-length": " 5 "}, 4, HTTPException)
    assert rejection.value.status_code == 413
    empty = core.KnowledgeUpload({}, 4, HTTPException)
    with pytest.raises(HTTPException):
        empty.finish(request, checked.append, unquote, str.strip)
    large = core.KnowledgeUpload({}, 4, HTTPException)
    large.append(b"ab")
    with pytest.raises(HTTPException):
        large.append(b"cde")
    assert not checked
    stream = core.KnowledgeUpload({}, 4, HTTPException)
    stream.append(b"ab")
    stream.append(b"cd")
    assert stream.finish(request, checked.append, unquote, str.strip) == ("a b", b"abcd")
    assert checked == [request]


def test_mcp_media_rechecks_the_chat_and_session_before_writing():
    from fastapi import HTTPException

    calls = []

    def missing(uid, chat):
        calls.append((uid, chat))
        raise HTTPException(404)

    checks = calls.append, calls.append, missing
    with closing(sqlite3.connect(":memory:")) as db, pytest.raises(HTTPException) as rejection:
        core.mcp_add_media(db, 3, "session", "chat", ("clip", "audio/mp3", "id"), checks, (None, None))
    assert rejection.value.status_code == 404 and calls == ["session", 3, (3, "chat")]


def test_ticket_rechecks_cleaner_after_reading_the_current_server():
    from fastapi import HTTPException
    import mcp_client

    session = SimpleNamespace(uid=2, sid=3, stamp=b"old")
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=2)))
    item = {"enabled": True, "secret_enc": b"old", "url": "https://example.test"}
    token = core.mcp_create_ticket(session, "photo", "file", ("file", "name"), (str.encode, str.upper), lambda: 10)

    def blocked(url):
        assert url == item["url"]
        raise mcp_client.refused("blocked", "cleaner_forced")

    client = SimpleNamespace(row=lambda uid, sid: item, refused=mcp_client.refused, require_destination=blocked)
    args = request, "photo", token, "file", (lambda: 11, 5), (bytes.decode, str.upper, ValueError), client
    with pytest.raises(HTTPException) as rejection:
        core.mcp_redeem_ticket(*args)
    assert rejection.value.detail["code"] == "cleaner_forced"
    item["secret_enc"] = b"changed"
    with pytest.raises(HTTPException) as rejection:
        core.mcp_redeem_ticket(*args)
    assert rejection.value.status_code == 404


def test_filtered_search_rechecks_visibility_before_reporting_fragments():
    from knowledge import Hit
    from knowledge_records import SearchOptions

    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE kb_documents(id, kb_id, attachment_id, name, created, deleted);
            CREATE TABLE kb_chunks(doc_id, n, text);
            INSERT INTO kb_documents VALUES ('doc', 'base', NULL, 'word.pdf', 0, NULL);
            INSERT INTO kb_chunks VALUES ('doc', 1, '[стр. 4] текст');
        """)
        allowed = {"base"}
        app = SimpleNamespace(visible_ids=lambda uid, ids: list(allowed.intersection(ids)),
                              CANDIDATES=30, Hit=Hit, _chunk_hash=None, NOTHING="нет")
        scope = {"kb_ids": ["base"]}
        plan = core.KnowledgeFilter(db, 1, scope, " текст ", SearchOptions(document_id="doc"),
                                    lambda at: date(2026, 1, 1), app)
        result = plan.finish(db, plan.exact, app)
        assert result["query"] == "текст" and result["hits"][0]["page"] == "4"
        allowed.clear()
        hidden = plan.finish(db, plan.exact, app)
        assert hidden["hits"] == [] and hidden["text"] == "нет" and hidden["sources"] == []


def test_deadline_verification_uses_the_same_key_including_the_hidden_tail():
    from knowledge_records import Lookup

    doc = {"id": "d", "name": "plan.txt"}
    line = "Срок 11.01.2026 " + "проект " * 200
    text = "Введение\n" + line + "отдел"
    row, = core.lookup_rows(doc["name"], text, Lookup(mode="deadlines"), 10)
    assert row["key"] == hashlib.sha256(("1\n" + line + "отдел").encode()).hexdigest()
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE kb_chunks(doc_id, n, text)")
        db.executemany("INSERT INTO kb_chunks VALUES ('d', ?, ?)", [(1, text[:400]), (2, text[390:])])
        assert core.knowledge_deadline_present(db, doc, row["key"], 10)
        db.execute("UPDATE kb_chunks SET text = text || ' 2' WHERE n = 2")
        assert not core.knowledge_deadline_present(db, doc, row["key"], 10)


def test_model_survey_uses_one_service_request_and_keeps_schema_choices_after_timeout():
    survey = core.McpModelSurvey()
    survey.sections["speech"] = ["voice"]
    assert survey.request_services()
    survey.failed(TimeoutError())
    assert not survey.request_services()
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE mcp_section_models(server_id, section, models)")
        result = survey.finish(db, 3, {"speech": {}, "chat": {}}, ["small"])
        assert result["error"] == {"message": "MCP не успел вернуть список инструментов"}
        assert result["sections"] == {"speech": {"available": ["voice"], "selected": None},
                                      "chat": {"available": ["small"], "selected": None}}


def test_subtitles_use_a_fixed_route_and_decode_split_bom_and_invalid_utf8():
    import asyncio
    import httpx
    from studio_native import execute

    aid = "art_" + "a" * 32
    path = f"/artifacts/{aid}/content"
    session = SimpleNamespace(headers=lambda *, rpc: {"Accept-Encoding": "gzip"} if not rpc else {})
    entry = {"id": aid, "name": "clip.srt", "mime_type": "text/plain", "download_path": path}
    request = lambda item: core.mcp_srt_request(session, {"artifacts": [item]}, "application/x-subrip", httpx.Headers)
    assert request(entry | {"download_path": "/other"}) is None
    route, headers = request(entry)
    assert route == path and headers == {"accept-encoding": "identity"}

    async def parts(extra=False):
        yield b"\xef"
        yield b"\xbb\xbfA\xff"
        if extra:
            yield b"B"

    assert asyncio.run(execute(core.read_limited(parts(True), 5))) is None
    body = asyncio.run(execute(core.read_limited(parts(), 5)))
    assert core.mcp_srt_text(body) == "A\ufffd"


def test_history_rejects_bad_cursor_before_disclosing_whether_a_record_exists():
    from fastapi import HTTPException
    import mcp_client

    options = set(), "image", 30
    checks = lambda section: None, mcp_client.refused
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE mcp_section_jobs(id, user_id, section, created)")
        db.execute("INSERT INTO mcp_section_jobs VALUES (?, 8, 'photo', 10)", ("a" * 32,))
        for cursor, status in (("x" * 32, 422), ("a" * 32, 404)):
            with pytest.raises(HTTPException) as error:
                core.mcp_history_listing(db, 7, "photo", cursor, False, options, checks)
            assert error.value.status_code == status


def test_retry_retains_temporary_errors_and_rolls_back_link_if_recording_fails():
    from fastapi import HTTPException

    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.executescript("""
            CREATE TABLE mcp_section_jobs(id, status, result);
            CREATE TABLE mcp_section_files(job_id, user_id, media_id);
            CREATE TABLE media(id, size);
            INSERT INTO media VALUES ('m', 23);
            INSERT INTO mcp_section_jobs VALUES ('r', 'failed', '{}');
        """)
        files = [{"id": name, "name": name, "mime": "image/png"} for name in ("lost", "ok")]
        saved = {"files": [], "retry_artifacts": files.copy()}
        events = []
        check = lambda uid: events.append((uid, db.in_transaction))
        for code in (503, 404):
            core.mcp_retry_commit(db, "r", 7, saved, files[0], (None, HTTPException(code)), check)
        assert saved == {"files": [], "retry_artifacts": [files[1]], "expired_artifacts": 1}
        db.executescript("""
            CREATE TRIGGER reject_update BEFORE UPDATE ON mcp_section_jobs
            BEGIN SELECT RAISE(ABORT, 'rejected'); END;
        """)
        with pytest.raises(sqlite3.IntegrityError):
            core.mcp_retry_commit(db, "r", 7, saved, files[1], ("m", None), check)
        assert events == [(7, False), (7, False), (7, True)]
        assert not db.in_transaction and not db.execute("SELECT * FROM mcp_section_files").fetchall()
