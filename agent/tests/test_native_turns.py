"""Граница Python и Rust на несоставных символах, лимитах и восстановлении ввода."""

import pytest

from studio_agent import attachments, diffs, events, mcp, timeline
from studio_agent.errors import Refused
from studio_agent.native import core


def test_surrogates_in_tool_results_are_not_utf8_round_tripped():
    path = "x\udc80.py"
    source = {"file_path": path, "old_string": "😀\udc80xx", "nested": [path]}
    clipped = events.clip(source, 3)
    assert clipped == {"file_path": "x\udc80…", "old_string": "😀\udc80…", "nested": ["x\udc80…"]}
    assert source["nested"] == [path]
    assert diffs.for_tool("Edit", source) == [{"path": path, "before": "😀\udc80xx"}]
    assert attachments.name(path) == "x.py"
    assert events.text_of([{"type": "text", "text": path}]) == path
    feed = events.Feed()
    feed.note({"k": "text", "text": "😀\udc80", "block": path})
    feed.note({"k": "text", "text": "x", "block": path})
    assert feed.position() == {"text": 4, "steps": 0}
    assert timeline.tail(feed.timeline, [], cut=2, prefix="…") == [
        {"kind": "text", "start": 0, "end": 1},
        {"kind": "text", "start": 1, "end": 3, "block": path},
    ]


def test_timeline_overflow_disables_future_position_hints():
    feed = events.Feed()
    for i in range(timeline.MAX_PARTS):
        feed.note({"k": "step", "id": str(i)})
    assert feed.position() == {"text": 0, "steps": timeline.MAX_PARTS}
    feed.note({"k": "text", "text": "x"})
    feed.note({"k": "step", "id": "late"})
    assert feed.timeline == [] and feed.position() is None


def test_snapshot_keeps_asks_when_they_already_use_the_history_budget(tmp_path, monkeypatch):
    from studio_agent import limits, sessions, turns

    monkeypatch.setattr(limits, "HISTORY_BUDGET", 80)
    turn = turns._Turn(tmp_path, "project", "chat", "turn")
    asks = [{"kind": "permission", "input": "я" * 100}]
    snap = turns.Runner._snapshot(turn, "ответ", [], asks)
    assert snap["e"]["asks"] == asks
    assert snap["e"]["text"] == sessions.HEAD_CUT + "\n" and snap["e"]["steps"] == []


def test_acknowledgement_is_all_or_nothing_and_only_for_its_scope():
    store = core.Unsent()
    frame = {"project": "a" * 16, "chat": "demo", "actor": 1}
    message = {"id": "b" * 16, "version": 3, "text": "текст"}
    store.remember(frame, [{**message, "actor": 1, "path": "local"}])
    versions = {message["id"]: message["version"]}
    with pytest.raises(Refused, match="invalid"):
        store.acknowledge({**frame, "items": [message["id"], ""], "versions": versions}, 200)
    for change in [{"project": "b" * 16}, {"chat": "other"}, {"actor": 2}]:
        assert store.watch({**frame, **change}, False) == {"running": False}
        store.acknowledge({**frame, **change, "items": list(versions), "versions": versions}, 200)
    assert store.watch(frame, True) == {"running": True, "unsent": [message]}
    store.acknowledge({**frame, "items": list(versions), "versions": versions}, 200)
    assert not len(store)


def test_mcp_rejects_malformed_headers_and_requires_explicit_capability():
    server = {"url": "https://example.org", "headers": {"X-Mode": "demo"}}
    config = {"mcpServers": {"test": server}}
    for header in ["x\n", "a=b", "\ud800", "ключ"]:
        with pytest.raises(Refused, match="invalid"):
            mcp.validate({"mcpServers": {"test": {**server, "headers": {header: "x"}}}}, "opencode")
    for url in [True, 1, ["https://example.org"], {"key": "x"},
                "https://example.org:0", "https://[bad", "https://example.org:99999"]:
        with pytest.raises(Refused, match="invalid"):
            mcp.validate({"mcpServers": {"test": {"url": url}}}, "opencode")
    with pytest.raises(Refused, match="unsupported"):
        mcp.opencode(config, {"agentCapabilities": {"mcpCapabilities": {"http": 1}}})
    assert mcp.codex(config)["mcp_servers"]["test"]["http_headers"] == server["headers"]
    assert mcp.claude(config) == {"test": server} and "enabled" not in server
