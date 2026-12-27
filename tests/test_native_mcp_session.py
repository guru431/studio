import pytest

from studio_native import core, reference


pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_server_validation_and_retained_values():
    for ids in ([1, 2], [True], [1, 1], [1, 2, 3], (1, 2), [2**100]):
        same("mcp_ids_valid", ids, 2)
    for name in ("Я", " ", "name\n", "\udfff", "a" * 1025, ""):
        same("mcp_name_valid", name)
        same("mcp_session_valid", name)
    previous = {"token": "old", "headers": {"X-Note": "example"}}
    for hdr in (None, {}, {"X-Note": None}, {"x-note": None}, {"HoSt": "name"}, {"Ok": "bad\n"},
                {"": ""}, {"П": "v"}, {"X": "x" * 8193}, {"X": "x" * 8192}, {"X": "я"}):
        same("mcp_connection_values", None, hdr, previous, {"host"})
    for token in ("", "value", "value\n", "a\udfff"):
        same("mcp_connection_values", token, None, previous, {"host"})
    assert previous["headers"] == {"X-Note": "example"}


def test_contract_and_repeated_observation():
    tool = {"name": "lookup", "description": "😁 я", "inputSchema": {"type": "object", "properties": {"x": {}}}}
    offered = dict(tool, extra=True)
    digest = same("mcp_signature", tool)
    assert same("mcp_signature", offered) == digest
    assert same("mcp_signature", tool | {"_meta": {}}) != digest
    approved = {"lookup": {"signature": digest}}
    for mode in ("confirm", "deny", "inherit"):
        for review in (approved, {}):
            same("mcp_review", tool, mode, review)
            for confirmation in (None, digest):
                same("mcp_contract_decision", [None, {}, tool], "lookup", offered, confirmation, mode, review)
    changed = tool | {"title": "Вызов"}
    assert same("mcp_contract_decision", [changed, tool], "lookup", tool, digest, "confirm", approved) == "changed"
    assert same("mcp_contract_decision", [tool], "lookup", tool, digest, "deny", {}) == "review"
    assert same("mcp_contract_decision", [], "lookup", tool, digest, "confirm", {}) == "review"


def test_catalog_and_call_candidates():
    hints = {"web"}, 300, 16
    tools = [{"name": "web", "title": " x "}, {"name": "local", "description": "z" * 2100},
             {"name": "upload", "_meta": {"studio/confirm": True}}]
    rules = {"local": {"confirm": "never", "open_world": 0}}
    for mode in ("confirm", "deny", "inherit"):
        listed = same("mcp_catalog_tools", tools, rules, (mode, {}), hints)
        for web in (True, False):
            for on in ({"upload"}, set()):
                same("mcp_chat_tools", tools, rules, (mode, {}), hints, ({"other"}, on, "upload"), web, True)
        assert bool(listed) == (mode != "deny")
    assert [t["name"] for t, _, _ in same("mcp_chat_tools", tools, rules, ("inherit", {}), hints,
                                          (set(), set(), "upload"), False, True)] == ["local"]
    same("mcp_without_specs", [{"function": t} for t in tools], {"local"})
    schema = {"type": "object"}
    by_name = [None, {"name": "upload", "inputSchema": []}, {"name": "job_result"}, {"name": "job_status"},
               {"name": "artifact_upload"}, {"name": "upload", "inputSchema": schema}]
    assert same("mcp_section_tools", by_name, {"upload"}) == ([("upload", by_name[-1], schema)], True, True)


def test_cache_order_forget_and_attachment_visibility():
    def run(api):
        cache = {(1, "a"): 1, (2, "b"): 2}
        api.mcp_cache_put(cache, (1, "a"), 3, 2)
        api.mcp_cache_put(cache, (1, "c"), 4, 2)
        before = list(cache.items())
        api.mcp_cache_forget(cache, 1)
        return before, cache
    assert run(core) == run(reference) == ([((1, "a"), 3), ((1, "c"), 4)], {})
    row = dict(id=1, name="имя", mime="audio/wav", size=2, created=3, media_id="hidden")
    assert "media_id" not in same("mcp_chat_media", [row])[0]
