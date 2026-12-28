"""Совместимость выбора источника и листания MCP с эталоном."""
from types import SimpleNamespace as Record

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_catalog_cursor_limits_duplicates_and_malformed_pages():
    def run(api, name, maximum, pages):
        cursor = api.McpPages(name, maximum, (10, 10, 2, 20))
        for page in pages:
            yield cursor.request()
            error, ready = cursor.accept(page)
            yield error, ready
            if error or ready:
                break

    for kind in ("tools", "prompts", "resources"):
        item = {"name": "x", "uri": "f"}
        page = {kind: [item], "nextCursor": "следующая"}
        for final in (page, {}, {kind: [item, item]}, {kind: [], "nextCursor": "x"}):
            for maximum in (0, 1, 2, 5):
                args = kind, maximum, (page, final)
                assert list(run(core, *args)) == list(run(reference, *args))


def test_selection_preserves_order_and_excludes_blocked_servers():
    gate = (" AND allowed = ?", ("a",))
    same("mcp_row_query", 1, 7, gate)
    same("mcp_row_query", None, 7, None)
    for ids in (None, [1, 4, 8]):
        same("mcp_rows_query", 1, gate, False, ids)
    sources = [{"id": i} for i in range(5)]
    assert same("mcp_enabled_sources", sources, [4, 6, 3, 0], lambda r, chat: r["id"] != chat, 3) == [
        sources[4], sources[0]]
    assert same("mcp_present_ids", [4, 6, 3, 0], [(0,), (4,)]) == [4, 0]
    for ids in ({1, 7}, set()):
        same("mcp_reached_query", ids)
    tools = [None, {}, {"name": "x", "inputSchema": {}}, {"name": "y"}]
    same("mcp_check_tools", tools)
    assert not same("mcp_valid_catalog", tools)
    assert same("mcp_visible_tools", tools, 1, 7, lambda u, s, t: t != "y") == [tools[2]]
    same("mcp_entry", tools, "name", "y", False)
    same("mcp_saved_models", [{"section": "photo", "models": '["model"]'}])
    same("mcp_policy_rows", [{"tool": "y", "mode": "always"}])


def test_session_error_and_identity():
    session = Record(disabled_ok=False, stamp=b"v", url="u")
    for enabled in (False, True):
        for stamp in (b"v", b"w"):
            same("mcp_session_current", session, {"enabled": enabled, "url": "u", "secret_enc": stamp})
    for arguments in ("", " ", "[]", '{"a": 1}', "false", '{}'):
        same("mcp_call_arguments", arguments)
    for api in (core, reference):
        for result in ({"error": None, "result": {}}, {"error": 1}, {"result": []}, {}, {"result": {"a": 1}}):
            assert api.mcp_session_result(session, result) == ({"a": 1} if result.get("result") else None)
            assert session.error == result.get("error")
        state = Record(failed=[], found=[], protected=set())
        item = dict(id=1, name="x", user_id=None, protected=1)
        assert not api.mcp_discovered(state, item, session, "failed")
        assert api.mcp_discovered(state, item, session, {"a": 1})
        assert state.failed == [("x", "failed")] and state.protected == {1}
        assert api.mcp_call_files(state.found, session, {"tool": "x"}, "ok",
                                  Record(document_result=lambda *args: args), lambda c: Record(files=True)) == [("x", "ok")]
