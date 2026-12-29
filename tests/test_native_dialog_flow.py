"""Проверки границ доступа и смены состояния во время обработки чата."""
from contextlib import closing
from hashlib import sha256
import math
import sqlite3
import struct
from types import SimpleNamespace

import pytest

from studio_native import core, reference


@pytest.fixture(params=[reference] if core is reference else [reference, core])
def engine(request):
    return request.param


def test_diff_checks_raw_size_and_decodes_bom_without_changing_line_breaks(engine, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes("α\r\n".encode("utf-8-sig"))
    b.write_bytes(b"01234567")
    assert engine.dialog_diff_read([a, b], 7) == ["α\r\n", None]
    b.write_bytes(b"\xff")
    assert engine.dialog_diff_read([a, b], 7) is None
    assert engine.dialog_diff_read([tmp_path / "missing"], 7) is None


def test_share_update_requires_both_the_original_link_and_the_same_preview(engine):
    source = {"id": "l", "token_enc": b"data"}
    body = SimpleNamespace(preview=False, expected_snapshot=sha256("lпрошлыйтеперь".encode()).hexdigest())
    data = {"messages": []}, "теперь", False
    handlers = bytes.decode, lambda row: {}, lambda prev: "прошлый", ValueError
    assert engine.dialog_share_update(source, source, True, body, data, handlers) is None
    assert engine.dialog_share_update(source, {"id": "l2"}, True, body, data, handlers) == "changed"
    assert engine.dialog_share_update(source, source, True, body, ({}, "новый", False), handlers) == "changed"
    assert engine.dialog_share_update(None, None, True, body, data, handlers) == "gone"


def test_repeated_api_answer_checks_consent_before_changing_variant(engine):
    seen = []
    body = SimpleNamespace(regenerate=True, external_ok=False)

    def transcript(chat, endpoint, model, *, confirmed):
        seen.append((endpoint, confirmed))
        return not confirmed, "consent"

    def variant(chat):
        seen.append(chat)
        return "m"

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE messages(chat_id, via, status)")
        db.execute("INSERT INTO messages VALUES ('c', 'browser', 'streaming')")
        data = db, "c", body, (None, "", None, []), (object(), "server", "model", 1)
        writers = None, variant, lambda conn, model: "target", transcript
        assert engine.turn_accept_user(*data, (True, None), writers) is None
        assert seen == [("target", False)]
        body.external_ok = True
        assert engine.turn_accept_user(*data, (True, None), writers) == ("m", "consent")
        assert seen == [("target", False), ("target", True), "c"]
        assert db.execute("SELECT status FROM messages").fetchone()[0] == "error"


def test_project_command_rechecks_files_before_publishing(engine, tmp_path):
    task = SimpleNamespace(user_id=12)
    args = {"filename": "list", "paths": ["z", "a"]}
    selections = {"z": "1", "a": "2"}
    plan = engine.dialog_project_command(task, "p", "pack_archive", args, None, str.strip,
                                         lambda *a: selections.copy())
    assert plan[0] == "list.zip"
    p = tmp_path / "тест"
    p.write_bytes(b"text")
    assert engine.dialog_command_inputs([("z", p), ("a", p)]) == [("z", b"text"), ("a", b"text")]
    checks = lambda current: "p", None, None, lambda *a: selections
    assert engine.dialog_project_verify(task, "p", "pack_archive", plan, checks)
    selections["z"] = "3"
    assert not engine.dialog_project_verify(task, "p", "pack_archive", plan, checks)


def test_memory_action_checks_protection_even_after_approval(engine):
    saved = []
    call = SimpleNamespace(name="memory_save", arguments="value")
    task = SimpleNamespace(user_id=7, chat_id="c", confirmed=None, protected=False)
    memory = SimpleNamespace(enabled=lambda *a: True, ITEM_MAX=10, save=lambda *a: saved.append(a))
    labels = "off", "protected", "saved", "missing", "forgotten"
    checks = lambda *a: "p", lambda *a: False, lambda args: {"text": " value "}, RuntimeError
    assert engine.dialog_memory_action(task, call, memory, checks, labels) == ({}, {"memory_text": "value"})
    task.confirmed = call
    task.protected = True
    assert engine.dialog_memory_action(task, call, memory, checks, labels)[0]["error"] == "protected"
    assert not saved
    task.protected = False
    result, card = engine.dialog_memory_action(task, call, memory, checks, labels)
    assert card is None and result == {"kind": "memory", "action": "save", "text": "saved"}
    assert saved == [(7, " value ", "p")]


def test_mcp_scope_cache_control_and_connector_rotation(engine):
    session = SimpleNamespace(uid=3, sid=5, owner_id=None, stamp=b"k", seq=0)
    key = engine.mcp_cache_key(session, lambda u, s: f"{s}-{u}", bytes.decode)
    assert key == (5, "k", "5-3")
    catalog = SimpleNamespace(at=10)
    assert engine.mcp_cache_lookup({key: catalog}, key, lambda: 19, 10) is catalog
    assert engine.mcp_cache_lookup({key: catalog}, key, lambda: 20, 10) is None
    item = {"enabled": True, "url": "https://example.test", "secret_enc": b"k"}
    current = item | {"secret_enc": b"next"}
    assert not engine.mcp_model_current(3, 5, current, item, lambda *a: True)
    assert not engine.mcp_cancel_allowed(3, 5, current, (item["url"], "k"), bytes.decode, lambda *a: True)


def test_mcp_initialization_rejects_bad_session_and_unknown_protocol(engine):
    session = SimpleNamespace(session=None, seq=0)
    request = engine.mcp_start_request(session, "initialize", {}, False)
    assert request["id"] == 1
    response = SimpleNamespace(status_code=200, headers={"mcp-session-id": "bad\nid"})
    with pytest.raises(ValueError):
        engine.mcp_response_header(session, "initialize", response, ValueError)
    assert session.session is None
    response.headers["mcp-session-id"] = "id"
    engine.mcp_response_header(session, "initialize", response, ValueError)
    assert session.session == "id"
    assert not engine.mcp_session_handshake(session, {"protocolVersion": "bad"}, "version")
    assert engine.mcp_session_handshake(session, {"protocolVersion": "version"}, "version")
    assert session.version == "version" and session.capabilities == {}
    assert "id" not in engine.mcp_start_request(session, "notifications/initialized", None, True)


def test_mcp_call_is_stopped_if_rights_change_after_upload(engine):
    session = SimpleNamespace(uid=3, sid=5)
    server = SimpleNamespace(refused=ValueError, row=lambda *a: {"protected": True},
                             has_url=lambda args: "url" in args, URL_REFUSED="url refused")
    with pytest.raises(ValueError, match="Нет доступа"):
        engine.mcp_section_invocation(session, "tool", {}, True, None, lambda *a: False, server)
    with pytest.raises(ValueError, match="url refused"):
        engine.mcp_section_invocation(session, "tool", {"url": "x"}, True, None, lambda *a: True, server)


def test_knowledge_normalization_preserves_float32_at_extreme_scales(engine):
    for values in ([1e308, 1e307], [1e-310, 5e-311], [0, -0.0], [3, 4]):
        norm = math.hypot(*values) or 1.0
        assert engine.knowledge_unit_vector(values) == struct.pack("=ff", *(v / norm for v in values))
    for values in ([True], [False], [float("inf")], []):
        with pytest.raises(ValueError):
            engine.knowledge_unit_vector(values)


def test_part_does_not_run_tools_on_truncated_reply(engine):
    task = SimpleNamespace(_fallback_calls=lambda *args: ("clean", [SimpleNamespace(name="call")]))
    limits = SimpleNamespace(BUSY=object(), TOO_LONG=object(), CUT_OFF="lost")
    specs = [{"function": {"name": "call"}}]
    args = task, specs, [], "raw"
    assert engine.dialog_part_decision(*args, None, limits, None)[:2] == ("stop", "lost")
    assert engine.dialog_part_decision(*args, "length", limits, None)[:2] == ("stop", None)
    action, _, calls, text = engine.dialog_part_decision(*args, "tool_calls", limits, None)
    assert action == "tools" and calls[0].name == "call" and text == "clean"


def test_summary_rejects_new_recipient_with_same_id(engine):
    old = SimpleNamespace(id=1, url="old")
    new = SimpleNamespace(id=1, url="new")
    row = {"connection_id": 1, "model": "m"}
    records = SimpleNamespace(_chat_connection=lambda *args: new)
    assert engine.dialog_summary_api(7, row, (old, "m"), records, lambda c, model: c.url) is None


def test_pdf_and_translation_recheck_after_read(engine):
    text, warning = engine.dialog_layer_output([("text", False), ("", True)], ("model",), 5, str, "", "{} из {}")
    assert text is None and warning == "1 из 2; model"
    checks = set, lambda *a: (1, "replacement"), lambda *a: False, ValueError
    with pytest.raises(ValueError, match="gone"):
        engine.dialog_translation_verify(3, "p", "f", "old", b"body", 4, checks)
    checks = lambda: {"translate"}, None, None, ValueError
    with pytest.raises(ValueError, match="screen_locked"):
        engine.dialog_translation_verify(3, "p", "f", "old", b"body", 4, checks)


def test_mcp_chunk_receipts_require_the_exact_artifact_and_end(engine):
    plan = {"structuredContent": {"id": "a", "chunk_size": 65536}}
    aid, ranges = engine.mcp_chunk_plan(plan, 65537, 131072, lambda r: r["structuredContent"], ValueError)
    assert aid == "a"
    assert [(a, b) for a, b, _, _ in ranges] == [(0, 65536), (65536, 65537)]
    part = {"id": aid, "received": 65536}
    engine.mcp_chunk_receipt(200, part, aid, 65536, ValueError, ValueError)
    for changed in ({"id": "b"}, {"received": 1}):
        with pytest.raises(ValueError):
            engine.mcp_chunk_receipt(200, part | changed, aid, 65536, ValueError, ValueError)
    with pytest.raises(ValueError):
        engine.mcp_chunk_receipt(200, part, aid, None, ValueError, ValueError)
    engine.mcp_chunk_receipt(200, part | {"ready": True}, aid, None, ValueError, ValueError)


def test_mcp_transfer_consent_can_be_revoked_through_cleaner(engine):
    mcp = SimpleNamespace(row=lambda *a: {"enabled": True, "secret_enc": b"abc"}, refused=ValueError)
    checks = mcp, lambda *a: True, lambda *a: False, bytes.decode, lambda row: {}
    row = {"id": "c", "connection_id": 1}
    body = SimpleNamespace(server_id=2, allow=True)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE chats(id, mcp_file_consent)")
        db.execute("INSERT INTO chats VALUES ('c', NULL)")
        with pytest.raises(ValueError, match="cleaner_forced"):
            engine.mcp_allow_files(db, 3, row, body, ("upload", "!"), checks)
        assert db.execute("SELECT mcp_file_consent FROM chats").fetchone()[0] is None
        body.allow = False
        engine.mcp_allow_files(db, 3, row, body, ("upload", "!"), checks)
        assert db.execute("SELECT mcp_file_consent FROM chats").fetchone()[0] == '{"2": "!abc"}'


def test_mcp_status_is_per_user_and_expires_at_deadline(engine):
    cache = {}
    key = 7, "u1"
    down = engine.mcp_status_save(cache, key, None, lambda: 10, 1, "failed")
    assert down == {"state": "down", "queue": 0, "message": "failed"}
    assert engine.mcp_status_cached(cache, key, lambda: 24, 15) == down
    assert engine.mcp_status_cached(cache, key, lambda: 25, 15) is None
    assert engine.mcp_status_cached(cache, (7, "u2"), lambda: 11, 15) is None
    engine.mcp_status_save(cache, (7, "u2"), {"state": "ok"}, lambda: 11, 1, "")
    assert list(cache) == [(7, "u2")]


def test_mcp_upload_does_not_decode_user_bytes_over_a_stored_photo(engine):
    checked = []
    session = SimpleNamespace(uid=3, sid=5)
    mcp = SimpleNamespace(row=lambda *a: {}, refused=ValueError)
    policy = SimpleNamespace(mcp_model_trusted=lambda item: True, require_media=lambda *args: checked.append(args))
    file = SimpleNamespace(media_id="stored", data="YQ==", name="name")
    with pytest.raises(ValueError):
        engine.mcp_prepare_file(session, "image", file, True, mcp, policy)
    assert checked == [(3, True, "stored")]
    file.media_id = None
    assert engine.mcp_prepare_file(session, "image", file, False, mcp, policy) is None
    assert engine.mcp_checked_bytes(file.data, 1, ValueError) == b"a"
    with pytest.raises(ValueError, match="too_big"):
        engine.mcp_checked_bytes("YWI=", 1, ValueError)


def test_artifact_access_is_checked_before_collecting_or_rendering(engine):
    task = SimpleNamespace(protected=True)
    body = SimpleNamespace(markdown="text")
    checks = None, None, None
    labels = "private", "invalid"
    assert engine.dialog_document_plan(None, task, body, 1, checks, labels) == "private"
    row = {"project_id": "p", "protected_used": True}
    source = None, 7, "c", "m", ("done", "text"), lambda *a: row, ValueError
    assert engine.dialog_artifact_source(*source) is None
    row["protected_used"] = False
    assert engine.dialog_artifact_source(*source) == ""
    assert engine.dialog_artifact_limit(7, "c", "m", ["a", "b"], 3, lambda *a: 2) == ["a"]
    assert engine.dialog_artifact_limit(7, "c", "m", ["a", "b"], 3, lambda *a: 5) == []


def test_observed_catalog_invalidates_only_a_changed_shared_source(engine):
    observed = []
    session = SimpleNamespace(sid=5, owner_id=None, headers=lambda: observed.append("live"))
    policy = SimpleNamespace(rule=lambda sid: ("confirm",), inventory=lambda tools: dict.fromkeys(tools),
                             observe=lambda sid, catalog: "new" in catalog)
    engine.mcp_observe_tools(session, ["old"], policy, observed.append, ValueError)
    assert observed == ["live"]
    engine.mcp_observe_tools(session, ["new"], policy, observed.append, ValueError)
    assert observed == ["live", "live", 5]
    session.owner_id = 7
    engine.mcp_observe_tools(session, ["new"], policy, observed.append, ValueError)
    assert observed == ["live", "live", 5]


def test_project_media_visibility_is_scoped_to_the_current_user(engine):
    policy = SimpleNamespace(RESTRICTED=SimpleNamespace(get=lambda: {"chat"}),
                             RESTRICTED_UID=SimpleNamespace(get=lambda: 7),
                             media_sections=lambda uid, mid: {"chat", "ocr"})
    assert not engine.dialog_project_visible(7, "media", policy)
    assert engine.dialog_project_visible(8, "media", policy)
    checks = lambda *a: None, lambda *a: False, None, ValueError
    assert engine.dialog_archive_asset(8, {}, {"user_id": 7}, "media", False, checks) is None
    with pytest.raises(ValueError, match="gone"):
        engine.dialog_archive_asset(8, {}, {"user_id": 7}, "media", True, checks)


def test_card_recovery_emits_only_state_changes(engine):
    events = []
    task = SimpleNamespace(card_wait=(10, 1), fresh=False, recovery=None, put=lambda *a: events.append(a))
    for _ in range(2):
        engine.dialog_card_accepted(task)
        engine.dialog_recovery_event(task, "continue")
    assert task.fresh and task.card_wait is None
    assert events == [("wait", None), ("recovery", {"stage": "continue"})]


def test_share_checks_live_session_before_access_and_pin_before_snapshot(engine):
    request = SimpleNamespace(cookies={})
    auth = SimpleNamespace(COOKIE="cookie", _live=lambda *a, **k: None)
    with pytest.raises(ValueError, match="closed"):
        engine.dialog_share_owner(request, "chat", auth, None, None, ValueError)
    assert engine.dialog_share_open({"pin_hash": "value"}, "", lambda *a: False, None, RuntimeError, ValueError) is None
    assert engine.dialog_share_notice({"notice": "cwd_mismatch"}, "different", "unknown") == "different"


def test_mcp_media_header_checks_limit_before_decode(engine):
    with pytest.raises(ValueError, match="invalid"):
        engine.mcp_media_header("abc", 2, None, None, TypeError, ValueError)
    assert engine.mcp_media_header("a", 2, str.upper, str, TypeError, ValueError) == "A"
    assert engine.mcp_media_header(None, 2, None, None, TypeError, ValueError) is None
