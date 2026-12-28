"""Байты JSON, числовые поля таблиц, ссылки и уведомления о копиях."""
import json
from types import SimpleNamespace

import pytest

from studio_native import core, reference


def test_http_response_matches_starlette():
    from fastapi.responses import JSONResponse as StandardResponse
    from http_json import JSONResponse

    for data in (None, {}, {"a": [1.0, False, "Значение\n🙂", 1e-8, -0.0]}, {1: "текст"}):
        expected = StandardResponse(data, 201, {"Cache-Control": "no-store"})
        response = JSONResponse(data, 201, {"Cache-Control": "no-store"})
        assert (response.body, response.raw_headers) == (expected.body, expected.raw_headers)
    for bad in (float("nan"), float("inf"), "\ud800"):
        with pytest.raises(ValueError) as expected:
            StandardResponse([bad])
        with pytest.raises(type(expected.value)):
            JSONResponse([bad])


def test_api_default_uses_native_render(studio, monkeypatch):
    from http_json import JSONResponse

    calls = []
    render = JSONResponse.render

    def watched(self, content):
        calls.append(content)
        return render(self, content)

    monkeypatch.setattr(JSONResponse, "render", watched)
    from conftest import make_user, signin
    make_user(studio, "owner")
    signin(studio, "owner")
    calls.clear()
    result = studio.c.get("/api/me")
    assert result.status_code == 200 and result.json() in calls


def test_json_bytes_and_size():
    for value in ([], 1, None, {"x": ["abc", {}, -0.0, False, 2**80, 2e99, "\nД😀<\t"]},
                  [float("inf")], {"non-standard": {4: "value"}}):
        assert core.json_utf8_size(value) == reference.json_utf8_size(value)
        for ascii_only in (False, True):
            for compact in (True, False):
                for width in (None, 0, 1, 2, 4):
                    opts = {"ensure_ascii": ascii_only, "compact": compact, "indent": width}
                    assert core.json_bytes(value, **opts) == reference.json_bytes(value, **opts)
    with pytest.raises(UnicodeEncodeError):
        core.json_bytes(["\udcff"], ensure_ascii=False)


def test_decimal_fields_keep_source_representation_and_duplicate_diagnostics():
    import chat_tables

    text = '{"a":1.230000000000000000001e+30,"b":[-0.00,120,1E3,12.3400]}'
    assert core.table_json(text) == reference.table_json(text) == {
        "a": "1.230000000000000000001e+30", "b": ["-0.00", 120, "1E3", "12.3400"]}
    duplicate = r'{"a":{"field":0,"\u0066ield":1}}'
    with pytest.raises(chat_tables.DuplicateField, match=r"Лист, строка 4: повторяется поле 'field'"):
        chat_tables._json(duplicate, "Лист", 4)
    with pytest.raises(json.JSONDecodeError):
        chat_tables._json('{"a": 0.1.1}', "Лист", 3)


def test_share_query_and_label_only_for_applicable_records():
    import chat_shares

    def label(value):
        return "Шифр" if value else None

    for kind in (None, "images", "videos", "transcripts", "speech_chats", chat_shares.OWUI):
        row = dict(item_kind=kind, chat_id=None, item_id="x", user_id=4, label=b"test", title=None)
        queries = (row, chat_shares.ITEMS, chat_shares.GALLERY_FEEDS)
        assert core.share_titles(*queries) == reference.share_titles(*queries)
        for item in (None, dict(title="Я", trashed=1)):
            values = row, item, chat_shares.SECTIONS, chat_shares.OWUI, label
            assert core.account_share(*values) == reference.account_share(*values)
            assert "label" not in core.account_share(*values)


def test_backup_alert_boundaries_and_session_name():
    for status in (None, dict(notified=False, at=10, problems=2), dict(notified=True, at=10, stale=True)):
        for limit in (None, 10, 11, 12):
            row = dict(value=json.dumps(status))
            assert core.backup_alert(row, 21, limit) == reference.backup_alert(row, 21, limit)
    assert core.session_label("  Дом  ") == "Дом"
    for label in ("\x00", "a\u200Bb", "\ud800", "\ue000"):
        with pytest.raises(ValueError):
            core.session_label(label)


def test_workspace_changes_and_mirror_plan_identity():
    scope = 9, 3, "project"
    for table in ("code_tabs", "code_member_tabs"):
        for op in ("open", "move", "close"):
            for row in (None, {"tabs": '["a","b"]', "active": "a"}, {"tabs": '["a"]', "active": None}):
                args = table, scope, row, op, "a", 1, 42
                assert core.workspace_tabs(*args) == reference.workspace_tabs(*args)
    left = {"путь": ["file", "a" * 64, 1, 0]}
    target = {"old": ["file", "b" * 64, 2, 0]}
    for current in (None, target, left):
        for state in (None, {}, target):
            pair = SimpleNamespace(state_y=state, synced=20, mark="different")
            args = (3, 5, "a", 7, {"root": "source"}, "d"), left, current, pair, False, None, (None, {}, {})
            assert core.mirror_compare(*args) == reference.mirror_compare(*args)


def test_project_tree_visibility_and_repeated_folder():
    nodes = {"a": {"parent_id": "b", "media_id": None}, "b": {"parent_id": None, "media_id": None}}
    items = [dict(id=str(n), name="sample", media_id=n, user_id=n // 3) for n in range(1, 9)]
    for implementation in (core, reference):
        args = "a", "a", lambda pid, key: nodes[key]
        assert implementation.folder_depth(*args, False, 2) == 2
        with pytest.raises(ValueError, match="depth"):
            implementation.folder_depth(*args, True, 2)
        cycle = {"parent_id": "a", "media_id": None}
        with pytest.raises(ValueError, match="folder"):
            implementation.folder_depth("a", "a", lambda *_: cycle, False, 2)
        visible = implementation.project_visible_items(items, 1, lambda user, mid: mid == 3,
                                                       lambda uid, owner, mid: mid != 4)
        assert visible == [("5", "sample", 5)]


def test_section_card_uses_limits_and_nfc_rule_text():
    schema = {"type": "object", "properties": {"diarization": {"type": "boolean"}}}
    tool = {"name": "transcribe", "inputSchema": schema, "_meta": {"studio/limits": {"max_seconds": 200}}}
    args = "transcribe", ("transcribe", tool, schema), {}, False, True, set(), 50
    assert core.section_offer(*args) == reference.section_offer(*args)
    rules = [("a\u0308", "Е\u0308лка"), ("b", None)], ["", "c"], "frame", "cut", 200, 300
    assert core.mcp_rule_block(*rules) == reference.mcp_rule_block(*rules)
