"""Проверка полей MCP при смене адреса и выборе инструмента."""
from types import SimpleNamespace

from studio_native import core


def test_update_cannot_reuse_fields_at_another_address(golden):
    old = {"token": "sample", "headers": {"X-Example": "old"}}
    for token, headers in ((None, {}), ("", None), ("", {"X-Example": None})):
        body = SimpleNamespace(token=token, headers=headers)
        assert golden(core.mcp_keep_fields, body)
        golden(core.mcp_updated_fields, body, old, True, set())
        golden(core.mcp_updated_fields, body, old, False, set())
    fresh = SimpleNamespace(token="", headers={"X-Example": "updated"})
    assert not golden(core.mcp_keep_fields, fresh)
    assert core.mcp_updated_fields(fresh, old, True, set()) == ("", fresh.headers)
    golden(core.mcp_updated_fields, fresh, old, True, {"x-example"})


def test_user_and_shared_settings_are_distinct(golden):
    body = SimpleNamespace(url="https://tools.example.test", protected=False, enabled=True,
                           default_new_tool_policy=None, dialog_default=False, model_fields_set=set())
    old = dict(url=body.url, enabled=1, protected=0, dialog_default=0, default_new_tool_policy="inherit")
    assert core.mcp_save_policy(False, body, old) == (0, 1, "inherit")
    assert core.mcp_save_policy(True, body, old) == (0, 0, "inherit")
    assert golden(core.mcp_same_server, body, old)
    body.protected = True
    assert not golden(core.mcp_same_server, body, old)
    golden(core.mcp_save_policy, False, body, old)
    body.url += "?q=1"
    golden(core.mcp_save_policy, True, body, old)
    body.protected = False
    body.default_new_tool_policy = "confirm"
    golden(core.mcp_save_policy, False, body, old)


def test_stamp_checks_and_upload_confirmation(golden):
    row = dict(id=6, enabled=1, protected=1, secret_enc=b"x")
    tool = dict(name="send")

    def stamp(_):
        return "current"

    for source in ({}, {"protected": False}, {"stamp": "changed"}, {"stamp": "current", "protected": True}):
        golden(core.mcp_source_current, row, source, stamp)
    for protected in (0, 1):
        for enabled in (0, 1):
            for value in ("current", "changed"):
                golden(core.mcp_copy_allowed, dict(row, protected=protected, enabled=enabled), {"stamp": value}, stamp)
    for enabled in (False, True):
        for restricted in (False, True):
            for offer in ((None, "off"), (None, "blocked"), ({"confirm": {}}, None), ({"confirm": None}, None)):
                for on in ({}, {6: ["send"]}):
                    golden(core.mcp_upload_refusal, row, tool, on, offer, (enabled, restricted), ("off", "via", "confirm"))


def test_contract_path_and_bounded_messages(golden):
    for path in ("", "status", "/a?b", "/a#b", "/файл"):
        golden(core.contract_path, path)
    assert core.contract_path("/artifacts/1/content") == b"/artifacts/1/content"
    for code in (404, 413, 429, 500):
        for msg in (" \nОтказ\u200b.\ud800 ", "", None, 1):
            golden(core.mcp_contract_failure, code, {"message": msg}, 4)


def test_forced_cleaner_selection_and_result_text(golden):
    conn = SimpleNamespace(kind="srvllm", s06=False, model_options={"photo": {"m": {"local": False}}})
    for supported in (False, True):
        for external in (False, True):
            result = golden(core.forced_cleaner_issue, conn, "photo", "m", supported, external,
                          lambda _: False, lambda *_: False)
            assert result == (("gateway" if supported else "section") if external else "srvllm")
    for kind in ("duplicate", "file", "search"):
        golden(core.model_step_text, {"kind": kind, "error": "gone"}, {"file"}, "dup", "cut", "offline")
    assert core.profile_tool_count(conn, "m", 0, 4, 8, lambda *_: True) == 0
    assert core.profile_tool_count(conn, "m", None, 4, 8, lambda *_: True) == 4
    mcp = SimpleNamespace(calls={"t": (SimpleNamespace(sid=5), "f", "s", 0)}, catalog_confirmation=lambda _: True)
    assert core.pending_tool_key(mcp, "t") == [5, "f", "s", True]
    assert core.pending_tool_key(mcp, "missing") is None
