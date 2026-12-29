from studio_native import core


def test_server_validation_and_retained_values(golden):
    for ids in ([1, 2], [True], [1, 1], [1, 2, 3], (1, 2), [2**100]):
        golden(core.mcp_ids_valid, ids, 2)
    for name in ("Я", " ", "name\n", "\udfff", "a" * 1025, ""):
        golden(core.mcp_name_valid, name)
        golden(core.mcp_session_valid, name)
    previous = {"token": "old", "headers": {"X-Note": "example"}}
    for hdr in (None, {}, {"X-Note": None}, {"x-note": None}, {"HoSt": "name"}, {"Ok": "bad\n"},
                {"": ""}, {"П": "v"}, {"X": "x" * 8193}, {"X": "x" * 8192}, {"X": "я"}):
        golden(core.mcp_connection_values, None, hdr, previous, {"host"})
    for token in ("", "value", "value\n", "a\udfff"):
        golden(core.mcp_connection_values, token, None, previous, {"host"})
    assert previous["headers"] == {"X-Note": "example"}


def test_contract_and_repeated_observation(golden):
    tool = {"name": "lookup", "description": "😁 я", "inputSchema": {"type": "object", "properties": {"x": {}}}}
    offered = dict(tool, extra=True)
    digest = core.mcp_signature(tool)
    assert digest == 'd477d5b7c5eabb8d23ddec7108bd930fba261b2e18db3463e22a1e347fb8c246'
    assert core.mcp_signature(offered) == digest
    assert golden(core.mcp_signature, tool | {"_meta": {}}) != digest
    approved = {"lookup": {"signature": digest}}
    for mode in ("confirm", "deny", "inherit"):
        for review in (approved, {}):
            golden(core.mcp_review, tool, mode, review)
            for confirmation in (None, digest):
                golden(core.mcp_contract_decision, [None, {}, tool], "lookup", offered, confirmation, mode, review)
    changed = tool | {"title": "Вызов"}
    assert core.mcp_contract_decision([changed, tool], "lookup", tool, digest, "confirm", approved) == "changed"
    assert core.mcp_contract_decision([tool], "lookup", tool, digest, "deny", {}) == "review"
    assert core.mcp_contract_decision([], "lookup", tool, digest, "confirm", {}) == "review"


def test_catalog_and_call_candidates(golden):
    hints = {"web"}, 300, 16
    tools = [{"name": "web", "title": " x "}, {"name": "local", "description": "z" * 2100},
             {"name": "upload", "_meta": {"studio/confirm": True}}]
    rules = {"local": {"confirm": "never", "open_world": 0}}
    for mode in ("confirm", "deny", "inherit"):
        listed = golden(core.mcp_catalog_tools, tools, rules, (mode, {}), hints)
        for web in (True, False):
            for on in ({"upload"}, set()):
                golden(core.mcp_chat_tools, tools, rules, (mode, {}), hints, ({"other"}, on, "upload"), web, True)
        assert bool(listed) == (mode != "deny")
    assert [t["name"] for t, _, _ in golden(core.mcp_chat_tools, tools, rules, ("inherit", {}), hints,
                                          (set(), set(), "upload"), False, True)] == ["local"]
    golden(core.mcp_without_specs, [{"function": t} for t in tools], {"local"})
    schema = {"type": "object"}
    by_name = [None, {"name": "upload", "inputSchema": []}, {"name": "job_result"}, {"name": "job_status"},
               {"name": "artifact_upload"}, {"name": "upload", "inputSchema": schema}]
    assert core.mcp_section_tools(by_name, {"upload"}) == ([("upload", by_name[-1], schema)], True, True)


def test_cache_order_forget_and_attachment_visibility(golden):
    def run(api):
        cache = {(1, "a"): 1, (2, "b"): 2}
        api.mcp_cache_put(cache, (1, "a"), 3, 2)
        api.mcp_cache_put(cache, (1, "c"), 4, 2)
        before = list(cache.items())
        api.mcp_cache_forget(cache, 1)
        return before, cache
    assert run(core) == ([((1, "a"), 3), ((1, "c"), 4)], {})
    row = dict(id=1, name="имя", mime="audio/wav", size=2, created=3, media_id="hidden")
    assert "media_id" not in golden(core.mcp_chat_media, [row])[0]
