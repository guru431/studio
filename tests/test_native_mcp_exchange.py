"""Проверка выбора источника и листания MCP."""
from types import SimpleNamespace as Record

from studio_native import core


def test_catalog_cursor_limits_duplicates_and_malformed_pages(golden):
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
                golden.check("run", list(run(core, *args)))


def test_selection_preserves_order_and_excludes_blocked_servers(golden):
    gate = (" AND allowed = ?", ("a",))
    golden(core.mcp_row_query, 1, 7, gate)
    assert core.mcp_row_query(None, 7, None) == ('SELECT * FROM mcp_servers WHERE id=? AND user_id IS ?', [7, None])
    for ids in (None, [1, 4, 8]):
        golden(core.mcp_rows_query, 1, gate, False, ids)
    sources = [{"id": i} for i in range(5)]
    assert core.mcp_enabled_sources(sources, [4, 6, 3, 0], lambda r, chat: r["id"] != chat, 3) == [
        sources[4], sources[0]]
    assert core.mcp_present_ids([4, 6, 3, 0], [(0,), (4,)]) == [4, 0]
    for ids in ({1, 7}, set()):
        golden(core.mcp_reached_query, ids)
    tools = [None, {}, {"name": "x", "inputSchema": {}}, {"name": "y"}]
    assert core.mcp_check_tools(tools) == {'tools': ['', 'x', 'y']}
    assert not golden(core.mcp_valid_catalog, tools)
    assert core.mcp_visible_tools(tools, 1, 7, lambda u, s, t: t != "y") == [tools[2]]
    assert core.mcp_entry(tools, "name", "y", False) == {'name': 'y'}
    assert core.mcp_saved_models([{"section": "photo", "models": '["model"]'}]) == {'photo': ['model']}
    assert core.mcp_policy_rows([{"tool": "y", "mode": "always"}]) == {'y': {'tool': 'y', 'mode': 'always'}}


def test_session_error_and_identity(golden):
    session = Record(disabled_ok=False, stamp=b"v", url="u")
    for enabled in (False, True):
        for stamp in (b"v", b"w"):
            golden(core.mcp_session_current, session, {"enabled": enabled, "url": "u", "secret_enc": stamp})
    for arguments in ("", " ", "[]", '{"a": 1}', "false", '{}'):
        golden(core.mcp_call_arguments, arguments)
    for result in ({"error": None, "result": {}}, {"error": 1}, {"result": []}, {}, {"result": {"a": 1}}):
        assert core.mcp_session_result(session, result) == ({"a": 1} if result.get("result") else None)
        assert session.error == result.get("error")
    state = Record(failed=[], found=[], protected=set())
    item = dict(id=1, name="x", user_id=None, protected=1)
    assert not core.mcp_discovered(state, item, session, "failed")
    assert core.mcp_discovered(state, item, session, {"a": 1})
    assert state.failed == [("x", "failed")] and state.protected == {1}
    assert core.mcp_call_files(state.found, session, {"tool": "x"}, "ok",
                              Record(document_result=lambda *args: args), lambda c: Record(files=True)) == [("x", "ok")]
