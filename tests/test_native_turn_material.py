"""Граница пересказа, отбор вложений и проверка адресов в аргументах MCP."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_nested_addresses_and_false_positives():
    import mcp_client as mcp
    patterns = (mcp.URL_RE, mcp.IPV6_RE, mcp.HOST_RE, mcp.IDN_RE)
    rules = (mcp.HOST_ZONES, mcp.FILE_EXTS, mcp.SECOND_LEVEL)
    for value in ("пример.рф", "example.org", "example.co.zz", "short.zz/path", "example.org:443", "xn--test",
                  "2001:db8::1", "::ffff:192.0.2.1", "https://example.test", "abc:def", "app.py:31", "a.unknown",
                  "path/to/word.md", "public.users.id", "1.2.3.4.5", "v1.2.3.4", "1.2.3.4", "\ud800", None):
        nested = [{"x": {value: [{"file": "report.docx"}]}}]
        assert core.argument_url(nested, patterns, rules) == reference.argument_url(nested, patterns, rules)
    deep = ["example.org"]
    for _ in range(1500):
        deep = [deep]
    assert core.argument_url(deep, patterns, rules)


def test_excerpt_estimate_actions_and_photo_reverse_map():
    docs = [dict(id="d", name="name", text="text"), dict(id="e", name="other", text="short")]
    for cut in (set(), {"e"}, {"d", "e"}):
        args = (cut, {"e"}, "kb", "guess")
        assert core.excerpt_guess(*args) == reference.excerpt_guess(*args)
        assert core.excerpt_actions(docs, cut) == reference.excerpt_actions(docs, cut)
    rows = [{"content": "z"}, {"content": [{"media_id": "d"}, {"text": "a"}, {"media_id": "e"}]}]
    assert core.photo_ids(rows) == reference.photo_ids(rows) == {"d", "e"}
    for engine in (reference, core):
        refs = {"other": "f"}
        assert engine.photo_index({"d": "data:1", "e": None}, refs) == ["e"]
        assert refs == {"data:1": "d", "other": "f"}


def test_history_boundary_and_tool_list():
    rows = [{"id": n} for n in ("a", "b", "c")]
    for stored in (None, ("summary", 1)):
        for upto in ("a", "b", "c", ""):
            assert core.active_summary_id(stored, rows, upto) == reference.active_summary_id(stored, rows, upto)
    for detail in (None, {}, {"code": "busy", "message": "old"}, {"code": "no_limit"}):
        args = (detail, {"no_limit": "large"}, "old", "new")
        assert core.summary_error(*args) == reference.summary_error(*args)
    for step in ({"kind": "part"}, {"kind": "search", "text": "x"}, {"error": "failed"}):
        assert core.builtin_text(step, "cut") == reference.builtin_text(step, "cut")
    tools = [{"function": {"name": n}} for n in ("a", "b", "c")]
    args = (("ask", "plan"), tools, {"b"}, (None, "memory", None, "part"))
    assert core.builtin_specs(*args) == reference.builtin_specs(*args)
    for error in (None, {"code": -32602}, {"message": "Unknown TOOL"}, {"message": "other"}):
        assert core.unknown_tool(error, "") == reference.unknown_tool(error, "")
