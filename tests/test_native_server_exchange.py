"""Проверка проверки прав участников, получателей моделей, LDAP и Cleaner."""
from types import SimpleNamespace
from uuid import UUID

import pytest

from studio_native import core


def test_directory_filter_and_guid_byte_order(golden):
    config = dict(url="ldaps://directory.example.test", base="DC=example,DC=test", group="CN=Group",
                  bind_dn="CN=Reader", bind_password="example")
    golden(core.ldap_connection, config, lambda *args: args)
    golden(core.ldap_connection, dict(config, bind_password=""), tuple)
    for name in ("а*b(я)\\", "a\x00@EXAMPLE.TEST", "login"):
        selector = golden(core.ldap_login, name)
        golden(core.ldap_filter, name, selector)
    guid = "abcde012-3456-789a-bcde-1234567890ab"
    for value in (guid.upper(), guid.replace("-", ""), "{" + guid + "}"):
        assert core.ldap_guid_filter(value) == '(objectGUID=\\12\\e0\\cd\\ab\\56\\34\\9a\\78\\bc\\de\\12\\34\\56\\78\\90\\ab)'
    assert [n for _, n in golden(core.ldap_batches, [guid] * 201)] == [100, 100, 1]
    entry = dict(type="searchResEntry", raw_attributes={"objectGUID": [UUID(guid).bytes_le]})
    assert core.ldap_identities([entry, entry]) == {guid}
    for bad in (dict(entry, type="searchResRef"), dict(entry, raw_attributes={}),
                dict(entry, raw_attributes={"objectGUID": [b"short"]})):
        golden(core.ldap_identities, [entry, bad])
    assert core.ldap_removed([{"ldap_guid": guid}, {"ldap_guid": "x"}], {guid}) == [{'ldap_guid': 'x'}]


def test_oidc_continuation_is_scoped_to_issuer_and_callback(golden):
    cfg = SimpleNamespace(issuer="https://id.example.test", redirect_uri="https://example.test/authorize")
    from cleaner_oidc import Flow

    flow = Flow("state", "nonce", "challenge")
    raw = golden(core.oidc_continuation, cfg, flow)
    assert core.oidc_pending(cfg, raw, Flow) == flow
    for attr in ("issuer", "redirect_uri"):
        other = SimpleNamespace(**{**vars(cfg), attr: "https://other.example.test"})
        assert core.oidc_pending(other, raw, Flow) is None
    for mode in (False, True):
        golden(core.oidc_return, cfg.redirect_uri, "a & b", {"code": "Тест #?&%/+", "error": "<&>"}, mode)
    for headers in ([], ["BASIC YTpi"], ["basic "], ["Basic"], ["Basic YTpi", "Basic YTpi"], ["Basic ==="]):
        golden(core.oidc_basic, headers)


def test_connection_card_and_default_choice_hide_ungranted_fields(golden):
    from connections import Connection, ConnPatch

    row = dict(id=3, user_id=None, name="Общий", kind="openai", base_url="https://example.test",
               linked='["chat","future","translate"]', server_only=1, cleaner=0, s06=0, via_cleaner=0, local_models=0,
               model_options='{"chat":{"alias":{"api_id":"gpt-5.2","local":true}}}')
    conn = golden(core.connection_record, row, 11, ("chat", "translate"), True, Connection)
    assert conn.sections == {"chat", "translate"}
    for shared_protocol in (True, False):
        changes = {}
        core.connection_moved(changes, conn, True, shared_protocol, False)
        golden.check("connection_moved", changes)
        assert changes["local_models"] == 0
        assert "local" not in changes["model_options"]
    assert core.section_ready([("chat", (conn, "m")), ("speech", None)], {"speech"}, lambda _: True) == {'chat': False, 'speech': False}
    values = core.connection_patch_values(conn, ConnPatch(name="Другое"))
    golden.check("connection_patch_values", (*values[:2], sorted(values[2]), *values[3:]))
    golden(core.connection_patch_values, conn, ConnPatch(kind="srvllm", base_url="https://example.test/", sections=[]))
    for model in (None, "alias", "a"):
        golden(core.connection_recipient, conn, model)
    assert core.connection_snapshot(conn, None) == (3, None, 'openai', 'https://example.test', None, 0, 0, 0)
    assert core.connection_snapshot(conn, {"token_enc": b"sample"}) == (3, None, 'openai', 'https://example.test', b'sample', 0, 0, 0)
    assert core.thinking_models(conn, ("alias", "other"), conn.model_options["chat"], "example.test", "custom", False) == ['alias']
    golden(core.section_resolve, [], None, None, None, "Чат")
    golden(core.section_resolve, [], None, 3, "missing", "Чат")
    item = {}
    core.connection_display(item, conn, True, (lambda: True, lambda: False), [], True, (True, True))
    assert item == {"cleaner_locked": True, "cleaner_offer": False, "shared": True,
                    "effort": True, "external": True, "suggestions": []}
    golden(core.group_name, "я" * 61)
    golden(core.group_name, "a\x00b")
    assert core.group_name(" \tГруппа\u001f") == 'Группа'
    for key in ("", "12345678", "12345678901", "длинная строка"):
        golden(core.token_hint, key)


def test_agent_exchange_and_lost_access(golden):
    from code_chats import Turn

    for row in (None, {"mobile": True}, {"mobile": False}):
        golden(core.agent_device_name, row, "sample")
    assert len(golden(core.agent_session_tag, "образец")) == 32
    assert core.agent_notice(4, "p", "c") == ('code/4/p/c', 'code-c')
    golden(core.agent_request_frame, "r", "read", "session", {"name": "a"})
    for reply in ({"ok": True, "data": {"a": 2}}, {"ok": 1}, {"ok": True}, {}):
        golden(core.agent_reply_data, reply)
    for turn in ("a" * 32, "а" * 32, "A" * 32, None):
        golden(core.phone_scope, 4, {"turn": turn, "project": "p", "chat": "c"})
    for mode in ("default", "danger-full-access", None):
        golden(core.agent_rights, mode, "test", {"test": ("default", "danger-full-access")}, {"test"})
    golden(core.agent_rights, "unknown", "test", {"test": ("default",)}, set())
    table = {(4, "p", "c"): SimpleNamespace(user_id=99)}
    assert core.agent_notice_owner(table, 4, 5, "p", "c", lambda *_: set()) is None
    assert core.agent_notice_owner(table, 4, 5, "p", "c", lambda *_: {"p"}) == 99
    assert core.agent_notice_owner(table, 4, 5, "p", "d", lambda *_: set()) == 5
    body = Turn(text="образец")
    assert not golden(core.agent_text_valid, body, 6)
    assert golden(core.agent_text_valid, body, 7)
    args = ("turn", body, {}, {"android_v1": True}, (1, 2, "p", "c", "claude"), ([], []), dict)
    golden(core.agent_turn_plan, *args)
    assert core.agent_turn_plan(*args[:3], {}, *args[4:]) == (None, {'text': 'образец', 'model': None, 'effort': None})
    with pytest.raises(ValueError, match="viewer"):
        core.agent_shared_args({}, ["p"], "p", "write", True, {"read"})
    out = {}
    core.agent_shared_args(out, ["p", "p2"], "p", "read", True, {"read"})
    assert out == {"shared_projects": ["p"], "shared_readonly": True}


def test_cli_body_budget_cancellation_and_late_replies(golden):
    rid = "1" * 32
    frame = dict(id=rid, turn="2" * 32, body="YQ==", more=True, path="/v1/messages")
    assert golden(core.cli_response, rid, {"status": 429, "end": True})["id"] == rid
    pending, discarding, writes, stopped = {}, {}, [], []

    def start(new_id, fields):
        assert new_id == rid and fields["turn"] == frame["turn"]
        return SimpleNamespace(parts=0, size=0, complete=False, turn=fields["turn"], purpose=None,
                               queue=SimpleNamespace(put_nowait=writes.append),
                               task=SimpleNamespace(cancel=lambda: stopped.append(rid)))

    def receive(payload, free):
        return core.cli_delivery(payload, pending, discarding, free, (8, 4, 2, 1), start)

    assert receive(frame, 4) == (rid, "accept", 4)
    assert writes == [("YQ==", False)] and pending[rid].size == 4
    assert receive(frame, 3) == (rid, "busy", 0)
    assert stopped == [rid] and rid in discarding
    assert receive(dict(frame, more=False), 8) is None
    assert not discarding and len(writes) == 1
    future = SimpleNamespace(done=lambda: bool(stopped))
    assert core.agent_pending({rid: future}, rid) is None
    stopped.clear()
    assert core.agent_pending({rid: future}, rid) is future


def test_mirror_candidates_exclusions_and_unknown_repositories(golden):
    mine, other = dict(id=1, grp=3, agent=4), dict(id=2, grp=3, agent=5)
    assert core.mirror_member([mine, other], 5) == other
    assert golden(core.mirror_pair_ok, mine, other)
    assert not golden(core.mirror_pair_ok, mine, mine)
    assert not golden(core.mirror_pair_ok, mine, dict(other, grp=1))
    assert core.mirror_candidates([mine, other], 3, [{"id": 5}, {"id": 6}]) == [{'id': 6}]
    golden(core.mirror_source_info, {"name": "Проект", "repositories": ["0" * 64]})
    golden(core.mirror_source_info, {"name": "x", "repositories": ["!"]})
    for review in (None, True, False):
        golden(core.mirror_settings, 1, False, review)
    assert core.mirror_policy(["output"], ["*.tmp"], 1) == {'exclude': ['output'], 'patterns': ['*.tmp']}
    golden(core.mirror_policy, [], ["*.tmp", "*.o"], 1)
    assert core.workspace_pin_data(('[{"aid":1,"pid":"p"}]',), 2, "p", True, 1) == '[{"aid": 2, "pid": "p"}]'
    golden(core.workspace_stale, [(0, 3, 52), (1, 4, 87)], 3)


def test_project_archive_protected_row_stops_before_file_access(golden):
    files = [{"user_id": 8, "protected": False, "id": "a", "download_name": "a.txt", "created": 3, "mime": "text/plain"}]
    assert core.project_file_fields(files[0], True) == (8, 'a', 'a.txt', 'text/plain')
    assert core.project_file_fields(dict(files[0], media_id=None, name="folder"), False) is None
    names = ["a" * 32, "b" * 32]
    golden(core.project_selected_rows, "p", names * 2, 4, lambda pid, key: {"id": key, "parent_id": pid})
    golden(core.project_selected_rows, "p", names, 2, lambda pid, key: {"id": key, "parent_id": key})
    entries = []
    block = files + [dict(files[0], id="b", protected=True)]
    assert not core.project_archive_chat(entries, block, True, 120, {}, pytest.fail, pytest.fail)
    assert not entries
    assert core.project_archive_chat(entries, files, None, 120, {}, lambda *_: None, lambda _, row, mid: mid)
    assert entries == [("a.txt", "a", 3)]


def test_audio_sources_and_early_refusal(golden):
    conn = SimpleNamespace(kind="openai", id=4, proxied=True, s06=False, base_url="https://models.example.test")
    assert core.diarize_models(conn, ["a", "b"], {"a": {"api_id": "test-diarize"}}) == ['a']
    choices = [(k, (conn, "a")) for k in ("transcribe", "translate", "speech")]
    golden(core.dub_sources, "single", choices, lambda _: True)
    golden(core.dub_sources, "samples", choices, lambda _: True)
    golden(core.dub_sources, "single", choices, lambda _: False)


def test_delivery_language_quiet_window_and_service_summary(golden):
    golden(core.push_payload, {"ru": "Задание", "en": "Job"}, "готово", "en", "ru", "/chat", "job")
    for start, end in [(None, None), (1200, 300)]:
        assert core.quiet_hours(start, end) is None
    golden(core.quiet_hours, 300, 300)
    golden(core.quiet_hours, 0, None)
    for browser in (None, "Edge 150", "Browser", "Mobile Browser 5"):
        golden(core.login_family, browser)
    storage = dict(share={"state": "ok"}, pending=4, check=dict(ok=True, at=3, skipped=0, private="local"))
    status = golden(core.service_summary, storage, {"ready": True}, (200, 1), {}, 0, {}, None)
    assert "private" not in status["backup_check"]
    assert core.mcp_decode(b'{"value":1000000000000000000000}', 8) == {'value': 1000000000000000000000}
    assert core.mcp_file_line("Документ", "folder/name", "id", lambda s, n: s[:n]) == '- Документ — path folder/name, artifact id'
