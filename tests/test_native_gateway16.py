"""Contracts at the asynchronous boundaries of Cleaner and Open WebUI."""
import asyncio
import base64
import hashlib
import hmac
import logging
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from starlette.datastructures import Headers

from studio_native import core


def test_manual_chat_keeps_original_authority_and_rechecks_after_io():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE cleaner_contexts(id, user_id, resource, connection_id, base_url, remote_id);
            INSERT INTO cleaner_contexts VALUES ('a', 1, 'manual', -4, 'https://one.test', 'old');
            CREATE TABLE cleaner_manual_access(user_id, active, base_url);
            INSERT INTO cleaner_manual_access VALUES (2, 1, 'https://two.test');
        """)
        request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=1)), query_params={})
        checked = []
        hooks = checked.append, HTTPException
        finish = checked.append, ValueError, HTTPException
        never = pytest.fail
        access = never, never, lambda row: "personal"
        plan = core.CleanerManualRequest(db, request, "a", "", 0, access, hooks)
        assert (plan.address, plan.path, plan.token) == ("https://one.test", "/chats/old", "personal")
        assert plan.finish(db, "GET", {}, finish) == {"url": "https://one.test/chats/old"}
        assert checked == [1, 1]
        db.execute("DELETE FROM cleaner_contexts")
        with pytest.raises(HTTPException) as missing:
            plan.finish(db, "GET", {}, finish)
        assert missing.value.status_code == 404

        request.state.user.id = 2
        with pytest.raises(HTTPException) as missing:
            core.CleanerManualRequest(db, request, "a", "", 0, access, hooks)
        assert missing.value.status_code == 404
        request.query_params["unified"] = "1"
        current = core.cleaner_manual_active(db, 2)

        def credentials(req, uid):
            assert req is request and uid == 2
            return current["base_url"], "session", current

        plan = core.CleanerManualRequest(db, request, "a", "/texts", 0, (credentials, never, never), hooks)
        assert (plan.address, plan.path) == ("https://two.test", "/chats/a/texts")
        db.execute("UPDATE cleaner_manual_access SET active = 0")
        with pytest.raises(ValueError, match="Подключение изменилось"):
            plan.finish(db, "POST", {"ok": True}, finish)


def test_replaced_gateway_commits_cleanup_before_reporting_conflict():
    replies = core.CleanerResponses(HTTPException, logging.getLogger("test"), None)
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.execute("CREATE TABLE cleaner_deletions(id, user_id, remote_id, base_url, token_enc, queued, route)")
        old = {"base_url": "https://one.test", "key": "old"}
        new = dict(old, key="new")
        hooks = pytest.fail, str.encode, "changed"
        with pytest.raises(HTTPException) as conflict:
            replies.store(db, ("chat", "a", 3), 4, ("id", "remote", 100), (old, new), hooks)
        assert conflict.value.status_code == 409 and not db.in_transaction
        assert db.execute("SELECT * FROM cleaner_deletions").fetchall() == [
            ("id", 4, "remote", old["base_url"], b"old", 100, 1)
        ]


def test_manual_activation_rolls_back_access_and_rejects_stale_snapshot_before_encrypting():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE cleaner_manual_access(id INTEGER PRIMARY KEY, user_id, base_url, remote_owner,
                token_enc, active DEFAULT 1, UNIQUE(user_id, base_url, remote_owner));
            CREATE TABLE cleaner_contexts(user_id, resource, connection_id, token_enc);
            INSERT INTO cleaner_manual_access VALUES(1, 3, 'https://one.test', 'owner', x'01', 1);
            INSERT INTO cleaner_contexts VALUES(3, 'manual', -1, x'01');
            CREATE TRIGGER reject_update BEFORE UPDATE ON cleaner_contexts
            BEGIN SELECT RAISE(ABORT, 'storage failure'); END;
        """)
        previous = core.cleaner_manual_active(db, 3)
        settings = previous["base_url"], "new", previous
        hooks = int, ValueError, str.encode
        with pytest.raises(sqlite3.IntegrityError, match="storage failure"):
            core.cleaner_confirm_manual(db, 3, {"owner": "owner"}, settings, hooks)
        assert not db.in_transaction and core.cleaner_manual_active(db, 3) == previous
        db.execute("UPDATE cleaner_manual_access SET active = 0")
        with pytest.raises(ValueError, match="Подключение изменилось"):
            core.cleaner_confirm_manual(db, 3, {"owner": "owner"}, settings, (int, ValueError, pytest.fail))


def test_oidc_binding_and_guard_precede_body_consumption():
    cfg = SimpleNamespace(issuer="https://studio.test", redirect_uri="https://cleaner.test/cb", secret="test-key")
    material = "\0".join((cfg.issuer, cfg.redirect_uri, cfg.secret)).encode()
    assert core.cleaner_client_binding(cfg) == hashlib.sha256(material).hexdigest()

    def error(code, status=400, **headers):
        return code, status, headers

    fields = Headers({"Content-Type": "application/json"})
    assert core.cleaner_token_guard(cfg, fields, "cleaner", True, hmac.compare_digest, error) == (
        "invalid_client", 401, {"WWW-Authenticate": 'Basic realm="Cleaner"'})
    assert core.cleaner_token_guard(cfg, fields, "cleaner", False, hmac.compare_digest, error) == (
        "invalid_client", 401, {})
    basic = base64.b64encode(f"cleaner:{cfg.secret}".encode()).decode()
    fields = Headers({"Content-Type": "application/json", "Authorization": f"Basic {basic}"})
    assert core.cleaner_token_guard(cfg, fields, "cleaner", False, hmac.compare_digest, error) is None
    assert core.cleaner_token_guard(cfg, fields, "cleaner", True, hmac.compare_digest, error) == (
        "invalid_request", 400, {})


def test_translation_reports_last_text_before_failure():
    received = []
    with pytest.raises(ValueError, match="заблокировал"):
        core.CleanerTranslation({"deliverable": False}, received.append, ValueError)
    job = core.CleanerTranslation({"deliverable": True}, received.append, ValueError)
    job.receive("progress", {"text": "first"})
    with pytest.raises(ValueError, match="failed"):
        job.receive("done", {"text": "last", "error": "failed"})
    assert received == ["first", "last"] and job.answer == "last"


def test_open_webui_resource_and_auth_challenges_share_single_retry_budget():
    base = "https://owui.test/prefix"
    original = {"params": {"page": 3}}
    plan = core.OwuiExchange(base, "/chats", "/check", 7, original)
    assert (plan.url, plan.probe) == (base + "/chats", base + "/check")
    first = plan.authorize("one")
    assert plan.challenge(httpx.Response(401))
    second = plan.authorize("two")
    assert not plan.challenge(httpx.Response(401))
    assert first == original | {"timeout": 7, "auth": "Bearer one"}
    assert second == original | {"timeout": 7, "auth": "Bearer two"}
    assert original == {"params": {"page": 3}}
    assert core.OwuiExchange(base, "/check", "/check", 7, {}).probe is None


def test_refresh_is_keyless_and_revocation_requires_a_valid_issued_session():
    account = core.OwuiAccount(1, 2, "account", "https://owui.test/prefix", None, "ok")
    endpoint = account.base_url + "/api/v1/auths/sessions/"
    body = {"request_id": "pending", "refresh_token": "fixture"}
    assert account.refresh(body, 3) == (endpoint + "refresh", {"timeout": 3, "keyless": True, "json": body})
    assert account.revoke("session", "token", 2) == (endpoint + "session", {"timeout": 2, "auth": "Bearer token"})
    assert account.revoke("..", "token", 2) is None
    assert account.revoke("session", None, 2) is None
    assert account.revoke("session", {"token": "malformed"}, 2) is None


def test_open_webui_folder_stops_at_duplicates_and_keeps_first_page_priority():
    folder = core.OwuiFolder("folder", 3)
    assert folder.next_page() == {"page": 1}
    folder.merge([{"id": "a", "v": 1}, {"id": "a", "v": 2}])
    assert folder.next_page() == {"page": 2}
    folder.merge([{"id": "a", "v": 3}])
    assert folder.next_page() is None
    assert folder.result() == {"chats": [{"id": "a", "v": 2}]}


def test_open_webui_delete_distinguishes_cleanup_from_discard_and_blocks_bulk_route():
    replies = core.OwuiResponses(HTTPException, logging.getLogger("test"), ({}, {}, {}), ({}, {"code": "gone"}))
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE owui_file_drafts(account_id, file_id)")
        db.executemany("INSERT INTO owui_file_drafts VALUES(1, ?)", [("a",), ("ALL",)])
        assert replies.delete_path("a", (db, 1)) == "/api/v1/files/a"
        assert replies.delete_path("b", None) == "/api/v1/files/b"
        for file_id, draft in (("a", (db, 2)), ("ALL", (db, 1)), ("all", None), ("..", None)):
            with pytest.raises(HTTPException) as missing:
                replies.delete_path(file_id, draft)
            assert missing.value.status_code == 404 and missing.value.detail == {"code": "gone"}


def test_open_webui_cancellation_disposes_uncertain_uploads_and_stops_tracking_exactly_once():
    events = []
    account = SimpleNamespace(id=1)
    links = SimpleNamespace(track=lambda *args: events.append(("track", *args)),
                            untrack=lambda *args: events.append(("untrack", *args)))
    drafts = SimpleNamespace(DB="db"), ["file"], lambda *args: events.append(("release", *args))
    for received in (False, True):
        events.clear()
        with pytest.raises(asyncio.CancelledError):
            with core.OwuiPost(account, None, "answer", links, lambda: events.append("check"), drafts) as post:
                if received:
                    post.received(422)
                raise asyncio.CancelledError
        assert events == ["check", ("track", account, "", "answer"),
                          ("release", "db", 1, ["file"], 422 if received else None), ("untrack", 1, "answer")]


def test_streamed_upload_rechecks_session_and_route_after_size_check():
    request = SimpleNamespace(headers={"content-type": "image/png", "x-studio-name": "test.png"})
    upload = core.OwuiIncoming(request.headers, 5, HTTPException, {}, {})
    upload.append(b"ab")
    upload.append(b"cde")
    actions = []
    checks = actions.append, lambda: actions.append("permit")
    size, name, image, _, files = upload.finish(request, checks, (str, str))
    assert actions == [request, "permit"]
    assert (size, name, image, files["file"][1]) == (5, "test.png", True, b"abcde")
    upload = core.OwuiIncoming({}, 5, HTTPException, {}, {})
    upload.append(b"1234")
    with pytest.raises(HTTPException) as excessive:
        upload.append(b"56")
    assert excessive.value.status_code == 413


def test_search_rechecks_internet_before_reading_fallback_key():
    plan = "search", "query", {"read_top": 2}, "topic"
    choice = core.WebTool(plan, None, (10, 2048, 100))
    allowed = [True]
    providers = pytest.fail, object(), lambda: allowed[0], ValueError
    assert choice.step(None, providers) == ("ddgs", "topic")
    assert choice.step(None, providers) == ("primary", "topic")
    allowed[0] = False
    with pytest.raises(ValueError, match="Интернет выключен"):
        choice.step(None, providers)
    assert choice.failure(RuntimeError("private"), ValueError) == {
        "kind": "search", "query": "topic", "error": "сбой инструмента: RuntimeError"}
    allowed[0] = True
    choice = core.WebTool(plan, None, (10, 2048, 100))
    providers = lambda: "key", None, lambda: allowed[0], ValueError
    assert choice.step(None, providers) == ("ddgs", "topic")
    assert choice.step(None, providers) == ("exa", ("key", "topic"))
    step = {"text": "matches", "results": [1, 2, 3]}
    assert choice.step(step, providers) == ("research", [1, 2])
    assert choice.step(["p" * 100, None], providers) == (
        None, {"results": [1, 2, 3], "text": "matches\n\n[1] " + "p" * 50 + "\n\n[2] Только описание из поиска."})


def test_catalogue_route_checks_access_before_resolving_any_provider_address():
    checks = []
    connection = SimpleNamespace(routed=True)
    assert core.provider_model_target(connection, True, checks.append) is None
    assert checks == [connection]
    gateway = SimpleNamespace(routed=False, base_url="https://gateway.test", kind="srvllm", s06=False, cleaner=False)
    assert core.provider_model_target(gateway, True, checks.append) == gateway.base_url + "/slot/models"
    assert core.provider_model_target(gateway, False, checks.append) == gateway.base_url + "/v1/models"
    assert core.provider_metadata_target(gateway, None) == gateway.base_url + "/model_group/info"
    assert core.provider_metadata_target(gateway, [{"id": "test"}]) is None
    gateway.s06 = True
    assert core.provider_metadata_target(gateway, []) is None
    assert core.provider_metadata_target(gateway, [{"id": "test"}]) == gateway.base_url + "/limits"


def test_section_replacement_rolls_back_removed_links_when_addition_is_refused():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.executescript("CREATE TABLE sample(section); INSERT INTO sample VALUES('chat');")

        def current(uid, cid):
            return [r[0] for r in db.execute("SELECT section FROM sample")]

        def remove(uid, section, cid):
            assert db.in_transaction
            db.execute("DELETE FROM sample WHERE section=?", (section,))

        def denied(uid, section, cid):
            assert section == "photo" and current(uid, cid) == []
            raise PermissionError

        with pytest.raises(PermissionError):
            core.section_replace_links(db, 3, 5, ["photo"], ("chat", "photo"), (str, current), (remove, denied))
        assert current(3, 5) == ["chat"] and not db.in_transaction
