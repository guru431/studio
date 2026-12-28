"""Совместимость проверки прав участников, получателей моделей, LDAP и Cleaner."""
from types import SimpleNamespace
from uuid import UUID

import pytest

from studio_native import core, reference


def same(name, *args):
    value = getattr(core, name)(*args)
    assert value == getattr(reference, name)(*args)
    return value


def invalid(name, *args):
    with pytest.raises(ValueError) as expected:
        getattr(reference, name)(*args)
    with pytest.raises(ValueError) as actual:
        getattr(core, name)(*args)
    assert actual.value.args == expected.value.args


def test_directory_filter_and_guid_byte_order():
    config = dict(url="ldaps://directory.example.test", base="DC=example,DC=test", group="CN=Group",
                  bind_dn="CN=Reader", bind_password="example")
    same("ldap_connection", config, lambda *args: args)
    invalid("ldap_connection", dict(config, bind_password=""), tuple)
    for name in ("а*b(я)\\", "a\x00@EXAMPLE.TEST", "login"):
        selector = same("ldap_login", name)
        same("ldap_filter", name, selector)
    guid = "abcde012-3456-789a-bcde-1234567890ab"
    for value in (guid.upper(), guid.replace("-", ""), "{" + guid + "}"):
        same("ldap_guid_filter", value)
    assert [n for _, n in same("ldap_batches", [guid] * 201)] == [100, 100, 1]
    entry = dict(type="searchResEntry", raw_attributes={"objectGUID": [UUID(guid).bytes_le]})
    assert same("ldap_identities", [entry, entry]) == {guid}
    for bad in (dict(entry, type="searchResRef"), dict(entry, raw_attributes={}),
                dict(entry, raw_attributes={"objectGUID": [b"short"]})):
        invalid("ldap_identities", [entry, bad])
    same("ldap_removed", [{"ldap_guid": guid}, {"ldap_guid": "x"}], {guid})


def test_oidc_continuation_is_scoped_to_issuer_and_callback():
    cfg = SimpleNamespace(issuer="https://id.example.test", redirect_uri="https://example.test/authorize")
    from cleaner_oidc import Flow

    flow = Flow("state", "nonce", "challenge")
    raw = same("oidc_continuation", cfg, flow)
    assert same("oidc_pending", cfg, raw, Flow) == flow
    for attr in ("issuer", "redirect_uri"):
        other = SimpleNamespace(**{**vars(cfg), attr: "https://other.example.test"})
        assert same("oidc_pending", other, raw, Flow) is None
    for mode in (False, True):
        same("oidc_return", cfg.redirect_uri, "a & b", {"code": "Тест #?&%/+", "error": "<&>"}, mode)
    for headers in ([], ["BASIC YTpi"], ["basic "], ["Basic"], ["Basic YTpi", "Basic YTpi"], ["Basic ==="]):
        same("oidc_basic", headers)


def test_connection_card_and_default_choice_hide_ungranted_fields():
    from connections import Connection, ConnPatch

    row = dict(id=3, user_id=None, name="Общий", kind="openai", base_url="https://example.test",
               linked='["chat","future","translate"]', server_only=1, cleaner=0, s06=0, via_cleaner=0, local_models=0,
               model_options='{"chat":{"alias":{"api_id":"gpt-5.2","local":true}}}')
    conn = same("connection_record", row, 11, ("chat", "translate"), True, Connection)
    assert conn.sections == {"chat", "translate"}
    for shared_protocol in (True, False):
        copies = [{}, {}]
        for module, changes in zip((core, reference), copies):
            module.connection_moved(changes, conn, True, shared_protocol, False)
        assert copies[0] == copies[1] and copies[0]["local_models"] == 0
        assert "local" not in copies[0]["model_options"]
    same("section_ready", [("chat", (conn, "m")), ("speech", None)], {"speech"}, lambda _: True)
    same("connection_patch_values", conn, ConnPatch(name="Другое"))
    same("connection_patch_values", conn, ConnPatch(kind="srvllm", base_url="https://example.test/", sections=[]))
    for model in (None, "alias", "a"):
        same("connection_recipient", conn, model)
    same("connection_snapshot", conn, None)
    same("connection_snapshot", conn, {"token_enc": b"sample"})
    same("thinking_models", conn, ("alias", "other"), conn.model_options["chat"], "example.test", "custom", False)
    invalid("section_resolve", [], None, None, None, "Чат")
    invalid("section_resolve", [], None, 3, "missing", "Чат")
    for implementation in (core, reference):
        item = {}
        implementation.connection_display(item, conn, True, (lambda: True, lambda: False), [], True, (True, True))
        assert item == {"cleaner_locked": True, "cleaner_offer": False, "shared": True,
                        "effort": True, "external": True, "suggestions": []}
    invalid("group_name", "я" * 61)
    invalid("group_name", "a\x00b")
    same("group_name", " \tГруппа\u001f")
    for key in ("", "12345678", "12345678901", "длинная строка"):
        same("token_hint", key)


def test_agent_exchange_and_lost_access():
    from code_chats import Turn

    for row in (None, {"mobile": True}, {"mobile": False}):
        same("agent_device_name", row, "sample")
    assert len(same("agent_session_tag", "образец")) == 32
    same("agent_notice", 4, "p", "c")
    same("agent_request_frame", "r", "read", "session", {"name": "a"})
    for reply in ({"ok": True, "data": {"a": 2}}, {"ok": 1}, {"ok": True}, {}):
        same("agent_reply_data", reply)
    for turn in ("a" * 32, "а" * 32, "A" * 32, None):
        same("phone_scope", 4, {"turn": turn, "project": "p", "chat": "c"})
    for mode in ("default", "danger-full-access", None):
        same("agent_rights", mode, "test", {"test": ("default", "danger-full-access")}, {"test"})
    invalid("agent_rights", "unknown", "test", {"test": ("default",)}, set())
    table = {(4, "p", "c"): SimpleNamespace(user_id=99)}
    assert same("agent_notice_owner", table, 4, 5, "p", "c", lambda *_: set()) is None
    assert same("agent_notice_owner", table, 4, 5, "p", "c", lambda *_: {"p"}) == 99
    assert same("agent_notice_owner", table, 4, 5, "p", "d", lambda *_: set()) == 5
    body = Turn(text="образец")
    assert not same("agent_text_valid", body, 6)
    assert same("agent_text_valid", body, 7)
    args = ("turn", body, {}, {"android_v1": True}, (1, 2, "p", "c", "claude"), ([], []), dict)
    invalid("agent_turn_plan", *args)
    same("agent_turn_plan", *args[:3], {}, *args[4:])
    for implementation in (core, reference):
        with pytest.raises(ValueError, match="viewer"):
            implementation.agent_shared_args({}, ["p"], "p", "write", True, {"read"})
        out = {}
        implementation.agent_shared_args(out, ["p", "p2"], "p", "read", True, {"read"})
        assert out == {"shared_projects": ["p"], "shared_readonly": True}


def test_cli_body_budget_cancellation_and_late_replies():
    rid = "1" * 32
    frame = dict(id=rid, turn="2" * 32, body="YQ==", more=True, path="/v1/messages")
    assert same("cli_response", rid, {"status": 429, "end": True})["id"] == rid
    for module in (core, reference):
        pending, discarding, writes, stopped = {}, {}, [], []

        def start(new_id, fields):
            assert new_id == rid and fields["turn"] == frame["turn"]
            return SimpleNamespace(parts=0, size=0, complete=False, turn=fields["turn"], purpose=None,
                                   queue=SimpleNamespace(put_nowait=writes.append),
                                   task=SimpleNamespace(cancel=lambda: stopped.append(rid)))

        def receive(payload, free):
            return module.cli_delivery(payload, pending, discarding, free, (8, 4, 2, 1), start)

        assert receive(frame, 4) == (rid, "accept", 4)
        assert writes == [("YQ==", False)] and pending[rid].size == 4
        assert receive(frame, 3) == (rid, "busy", 0)
        assert stopped == [rid] and rid in discarding
        assert receive(dict(frame, more=False), 8) is None
        assert not discarding and len(writes) == 1
        future = SimpleNamespace(done=lambda: bool(stopped))
        assert module.agent_pending({rid: future}, rid) is None
        stopped.clear()
        assert module.agent_pending({rid: future}, rid) is future


def test_mirror_candidates_exclusions_and_unknown_repositories():
    mine, other = dict(id=1, grp=3, agent=4), dict(id=2, grp=3, agent=5)
    assert same("mirror_member", [mine, other], 5) == other
    assert same("mirror_pair_ok", mine, other)
    assert not same("mirror_pair_ok", mine, mine)
    assert not same("mirror_pair_ok", mine, dict(other, grp=1))
    same("mirror_candidates", [mine, other], 3, [{"id": 5}, {"id": 6}])
    same("mirror_source_info", {"name": "Проект", "repositories": ["0" * 64]})
    invalid("mirror_source_info", {"name": "x", "repositories": ["!"]})
    for review in (None, True, False):
        same("mirror_settings", 1, False, review)
    same("mirror_policy", ["output"], ["*.tmp"], 1)
    invalid("mirror_policy", [], ["*.tmp", "*.o"], 1)
    same("workspace_pin_data", ('[{"aid":1,"pid":"p"}]',), 2, "p", True, 1)
    same("workspace_stale", [(0, 3, 52), (1, 4, 87)], 3)


def test_project_archive_protected_row_stops_before_file_access():
    files = [{"user_id": 8, "protected": False, "id": "a", "download_name": "a.txt", "created": 3, "mime": "text/plain"}]
    same("project_file_fields", files[0], True)
    same("project_file_fields", dict(files[0], media_id=None, name="folder"), False)
    names = ["a" * 32, "b" * 32]
    same("project_selected_rows", "p", names * 2, 4, lambda pid, key: {"id": key, "parent_id": pid})
    invalid("project_selected_rows", "p", names, 2, lambda pid, key: {"id": key, "parent_id": key})
    for module in (core, reference):
        entries = []
        block = files + [dict(files[0], id="b", protected=True)]
        assert not module.project_archive_chat(entries, block, True, 120, {}, pytest.fail, pytest.fail)
        assert not entries
        assert module.project_archive_chat(entries, files, None, 120, {}, lambda *_: None, lambda _, row, mid: mid)
        assert entries == [("a.txt", "a", 3)]


def test_audio_sources_and_early_refusal():
    conn = SimpleNamespace(kind="openai", id=4, proxied=True, s06=False, base_url="https://models.example.test")
    same("diarize_models", conn, ["a", "b"], {"a": {"api_id": "test-diarize"}})
    choices = [(k, (conn, "a")) for k in ("transcribe", "translate", "speech")]
    same("dub_sources", "single", choices, lambda _: True)
    invalid("dub_sources", "samples", choices, lambda _: True)
    invalid("dub_sources", "single", choices, lambda _: False)


def test_delivery_language_quiet_window_and_service_summary():
    same("push_payload", {"ru": "Задание", "en": "Job"}, "готово", "en", "ru", "/chat", "job")
    for start, end in [(None, None), (1200, 300)]:
        same("quiet_hours", start, end)
    invalid("quiet_hours", 300, 300)
    invalid("quiet_hours", 0, None)
    for browser in (None, "Edge 150", "Browser", "Mobile Browser 5"):
        same("login_family", browser)
    storage = dict(share={"state": "ok"}, pending=4, check=dict(ok=True, at=3, skipped=0, private="local"))
    status = same("service_summary", storage, {"ready": True}, (200, 1), {}, 0, {}, None)
    assert "private" not in status["backup_check"]
    same("mcp_decode", b'{"value":1000000000000000000000}', 8)
    same("mcp_file_line", "Документ", "folder/name", "id", lambda s, n: s[:n])
