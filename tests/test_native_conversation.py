"""Паритет Rust с исходным деревом без расширения для чата, проектов, MCP и навыков."""
from collections import namedtuple
from copy import deepcopy
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    original = deepcopy(args)
    expected = getattr(reference, name)(*original)
    actual = getattr(core, name)(*args)
    assert actual == expected
    assert args == original
    return actual


def test_project_names_and_batch_import_without_writes():
    for name in ("", " . ", "Nul", "№", "lPt³.pdf", "conin$", "x\x7f", " x ", " ..abc", "😀" * 182, "a/b", "a\\b"):
        for source in (False, True):
            same("project_name", name, 180, source)
    same("available_project_name", "ẞ.Txt", {"ss.txt", "ss (2).txt"}, 180)
    same("available_project_name", "x." + "a" * 25, set("x"), 180)

    def children(parent):
        return {None: [dict(name_key="a", id="a", media_id=None)],
                "a": [dict(name_key="b", id="b", media_id="m")]}[parent]

    files = [("a/B", 1), ("a/B/c", 3), (" a /c", 2), ("A/c", 4), ("d/e", 0), ("d", 0), ("a/c/f", 3),
             ("bad/", 7), ("bad/one", 2**100), ("d/e/f/g", 2), ("A/CON.txt", 1), ("ß", 2), ("ss", 2)]
    assert same("project_import", files, None, children, 2, 180, 5) == [
        "exists", "exists", None, "exists", None, "exists", "exists", "invalid", "too_large", "invalid",
        "invalid", None, "exists"]


def test_project_tree_visibility_reparent_and_index():
    rows = [dict(id="f", parent_id=None, name="dir", media_id=None, user_id=2),
            dict(id="g", parent_id="f", name="sub", media_id=None, user_id=1),
            dict(id="h", parent_id="g", name="docs", media_id=None, user_id=1),
            dict(id="a", parent_id="h", name="a.txt", media_id="m", user_id=2),
            dict(id="b", parent_id=None, name="b", media_id="n", user_id=1)]
    assert same("project_reparent", rows, 1) == [(rows[3], "f")]
    assert same("project_preview", rows, ["чат.docx"])[3]["path"] == "dir/sub/docs/a.txt"
    sizes = [dict(r, folder="dir", size=12) for r in rows]
    sizes.append(dict(folder="expired"))
    assert same("project_totals", ["dir", "empty"], sizes, {(1, "n")})["dir"] == dict(files=1, size=12, folders=3)
    docs = [(0, "One.TXT", "a", 30, None, None, None), (0, "Two.txt", "b", 30, None, None, "bad"),
            (0, "Three.txt", "c", 0, None, None, None), (0, "Four.doc", "d", 22, None, None, None),
            (0, "Five.txt", "e", 4, 1, 0, None)]
    assert same("project_index", docs, 30, {".txt"}) == dict(pending=1, failed=1, empty=1, unsupported=1)


def test_mcp_pages_truncation_empty_filtered_page_and_repeated_cursor():
    limits = (10, 4, 1, 8)
    for kind, batch in [("tools", [None, {}]), ("prompts", [{"name": "a", "description": "abcde"}, {}]),
                        ("resources", [None, {"uri": ""}, {"uri": "x"}])]:
        for cursor in (None, [], "next", "seen", "x" * 8193, {}):
            for room in (1, 2):
                same("mcp_page", {kind: batch, "nextCursor": cursor}, kind, {"seen"}, room, limits)
    same("mcp_page", {}, "tools", set(), 4, limits)
    same("mcp_page", {"tools": [], "nextCursor": "again"}, "tools", set(), 4, limits)


def test_mcp_texts_count_unicode_bytes_and_only_user_prompts():
    for name in ["name.1", "имя", "a" * 129, "test:1", None]:
        same("mcp_tool_valid", dict(name=name, inputSchema={}), True)
        same("prompt_valid", name, {"a": "x"}, 1, 1)
    same("prompt_valid", "ok", {"a": 1}, 2, 4)
    texts = [dict(type="text", text=t) for t in ("a😀", "б", "\ud800")]
    messages = [dict(role="user", content=t) for t in texts] + [dict(role="assistant", content=texts[0])]
    for n in (1, 3, 5, 7, 8, 20):
        same("mcp_prompt_text", dict(messages=messages), n)
        same("mcp_resource_text", dict(contents=texts), n)
    item = dict(title="", description="read", arguments=[], name="start")
    same("mcp_suggestions", [dict(id=4, name="server")], [[item]])


def test_mcp_offers_name_collisions_limits_and_unified_search():
    tools = [dict(name="web_search_ddgs", inputSchema={}, _meta={"studio/web-search": "ddgs"}, description="😀" * 12),
             dict(name="read.page", inputSchema={}, description=None), dict(name="read:page", inputSchema={})]
    for cap in (2, 4):
        for automatic in (True, False):
            candidates = [(t, True, automatic) for t in tools]
            offers, truncated = same("mcp_offers", "Поиск", candidates, {"mcp_poisk__read_page": 1}, (cap, 27, 24, 64))
            assert offers[0][-1] is automatic and truncated == (cap == 2)
    same("mcp_accepts_name", [None, dict(name="upload", inputSchema={"properties": {"name": None}})], "upload")
    rows = [dict(id=i, user_id=1 if i == 2 else None, dialog_default=True) for i in range(6)]
    assert same("mcp_defaults", [5], rows, {0, 3}, 3) == [5, 1, 4]
    files = [dict(message_id=i, id=i, name="f", size=0, mime="x", media_id="m") for i in range(4)]
    assert [r["id"] for r in same("mcp_candidates", files, files[:1], {1}, 2)] == [0, 2, 0]


def test_pages_count_chosen_preserve_turn_and_attachment_privacy():
    rows = [dict(id=str(n), role="user" if n % 3 == 0 else "assistant", unchosen=n % 3 == 1) for n in range(8, -1, -1)]
    for since in (None, "0", "3", "7"):
        same("conversation_page", rows, 2, since)
    same("conversation_title", "\x1d  Заголовок  \u2028строка", 8)
    same("edited_files", rows, {"1", "3"})
    same("edited_files", rows, {"missing"})
    groups = [dict(attachment_id=n, id=i, unread=True, state=state)
              for i, (n, state) in enumerate([(1, "failed"), (1, "live"), (2, "failed"), (1, "live")])]
    scans, rescan = same("scan_groups", groups, {"live"})
    files = [dict(id=i, name="test", chars=0, kind="document", text=None, media_id="m",
                  source_transcript_id=i, message_role="assistant", mime="text/html", artifact_name="a")
             for i in [1, 2]]
    for protected in (False, True):
        views = same("attachment_views", files, scans, {2}, rescan, {1}, protected, lambda *_: "html")
        assert ("preview_kind" in views[1]) != protected
        assert views[1]["ocr"] == {"id": 1} and views[2]["rescan"]


def test_summary_skill_budget_and_acknowledgement():
    messages = [dict(role=r, content="x" * 10) for r in ("system", "user", "assistant", "user", "assistant", "user")]
    for target in range(0, 40, 2):
        same("summary_boundary", messages, 5, 2.5, target, 4, lambda i: ("id", "long skill") if i == 3 else None)
    for candidate in ("", "  ", "да ", "ещё один итог 😀"):
        same("summary_candidate", candidate, "ранний итог", "читал\n\nassistant: да  ", 8)


def test_resume_tool_names_and_memory_need_unambiguous_prefix():
    data = dict(call=dict(name="a", id="i", arguments="{}"), rest=[dict(name="b", id="j", arguments="x")],
                targets={"a": [3, "read", "files"], "b": [4, "write", "other"]})
    same("resumed_calls", data, {"renamed": (SimpleNamespace(sid=3), "read", "files", {})})
    calls = [SimpleNamespace(id="", name="search", arguments="bad"), SimpleNamespace(**data["call"])]
    same("tool_message", calls, "", 3, lambda s: {} if s == "{}" else None)
    for token in ("[ ABCDEF0 ]", "abcdef", "a", None, 1, "abcdef1"):
        same("memory_target", ["abcdef01", "abcdef11"], token)
    for text in ("  a\x1cb \n", "😀", "   ", "more than 8"):
        same("memory_entry", text, 8)
    for args in ({}, {"query": "abc"}, {"query": " x ", "kb_ids": None, "kind": "doc"},
                 {"query": "abc", "kb_ids": [False]}, {"query": "ok", "kb_ids": ["one"]}):
        same("knowledge_arguments", args, 4)


def test_personal_libraries_no_raw_columns_and_legacy_buttons():
    rows = [dict(id=i, user_id=11, name=name, lang="ru", description="", scope="agents", text=name,
                 quick=1, parts=0, position=i, builtin=name, origin=None, created=0, updated=1)
            for i, name in enumerate(("one", "two", "three", None))]
    for defaults in (True, False):
        assert "user_id" not in same("role_rows", rows, defaults)[0]
        assert ("text" in same("skill_rows", rows, defaults, False)[0]) == defaults
    same("role_copies", rows, {1}, 2)
    same("skill_defaults", rows, {"one"}, True, {"two"}, ("one", "two", "three", "default-3"))
    assert same("skill_defaults", rows, set(), False, (), None) == []
    batches = (("one",), ("two",), ("three",))
    actions = [dict(title="1", text="one"), dict(title="custom", text="my text")]
    same("skill_legacy", actions, rows, batches)
    Button = namedtuple("Button", "key name scope quick")
    buttons = [Button("one", "One", "agents", True), Button("two", "Two", "agents", True)]
    for n in (1, 2):
        for version in ("1", "2", "3"):
            same("skill_extension", buttons[:n], version, False, {(buttons[0],)}, {"ru": set(), "en": {"One"}}, batches)


def test_owui_model_settings_account_and_attachments():
    for version in ("0.10", "0.13.4", "1.0", "١.٠", "dev"):
        same("owui_version", version, (0, 13))
    account = dict(id=1, base_url="https://example.test", version="0.13", state="ok", label="work", who_enc="hidden")
    for who in [{}, dict(name="user", email="u@example.test", owui_user_id="x")]:
        assert "who_enc" not in same("owui_account", account, who, None)
    for folders in (False, True):
        same("owui_lists", [dict(id="a", name="name", title="title")], folders)
    models = [dict(id="agent:abc"), dict(id="x", info=dict(meta={"hidden": True})), dict(id="m")]
    for lang in (None, "en-US"):
        same("owui_catalog", models, lang)
    for name in ("agent:abc", "unknown", "x", "m"):
        same("owui_options", models, {"ui": {"tools": []}}, name)
    for meta in (None, {"name": 9}, {"name": "", "size": 6, "content_type": "audio/mpeg"}):
        same("owui_attachment", dict(meta=meta, filename="foo", collection_name="c"), "file-id")


def test_owui_answers_use_original_choices_and_snapshot_drops_reasoning():
    questions = [dict(id="a", options=[{"label": "ok"}], allow_other=False)]
    for n in (0, 1, -1, True):
        out = same("owui_answers", questions, {"a": dict(type="option", option_index=n, label="substituted")})
        if out:
            assert out["a"]["label"] == "ok"
    same("owui_answers", questions, {"a": dict(type="other", text="answer")})
    questions[0]["allow_other"] = True
    same("owui_answers", questions, {"a": dict(type="other", text="answer")})
    message = dict(role="assistant", text="answer", files=[dict(name="file", url="private")],
                   tools=[dict(name="read", result=None)], reasoning="private", done=True, error=None)
    shot = same("owui_snapshot", dict(title="chat", messages=[dict(role="system"), message]))
    assert "private" not in str(shot)


def test_owui_socket_callback_prefixes_heartbeat_and_finished_turns():
    for body in ('{"pingInterval":20000,"pingTimeout":30000}', '[]', '{}', 'x',
                 '{"pingInterval":true,"pingTimeout":1}', '{"pingInterval":600000,"pingTimeout":10}'):
        same("owui_silence", body, 5, 600, 60)
    for body in ('/other,2[]', '/,23[]', '77["callback"]', '[1]', '["events"]', 'garbage',
                 '["events",{"chat_id":"c","data":{"type":"chat:title","data":"title"}}]'):
        same("owui_frame", body)
    for kind in ("active", "done", "pending", "title"):
        same("owui_release", dict(type=kind, message_id="m", chat_id="c", active=False),
             {"m": "c", "extra": "", "old": "c"})


def test_stream_frames_and_completion_reasons():
    for kind in ("delta", "think", "error", "unknown", "ping"):
        same("chat_event", kind, '«да» "😀\\' + "".join(chr(n) for n in range(32)))
    for kind in ("wait", "think"):
        same("chat_event", kind, None)
    for kind in ("source", "part", "done"):
        same("chat_event", kind, {"title": "a", "n": 1})
    for ending in ("tool_calls", "length", "stop", None):
        for content in ("", "часть"):
            for mcp in (True, False):
                same("chat_end", ending, False, "\t", content, mcp, True)


def test_stream_steps_preserve_identity_cache_and_source_privacy():
    steps, encoded = [], []
    tool = dict(kind="mcp", server="s", tool="read", text="private")
    raw, source = same("chat_step", steps, encoded, tool, None)
    assert '"sid": null' in raw and "sid" not in tool and "text" not in source
    step = dict(kind="part", text="", state="running")
    same("chat_step", steps, encoded, step, None)
    same("chat_step", steps, encoded, tool, 1)
    assert steps[-1]["text"] == "" and steps[-1] is not tool
    step.update(state="done", text="summary")
    same("chat_step", steps, encoded, step, None)
    assert len(steps) == len(encoded) == 3 and "summary" in encoded[1]
    same("chat_step", steps, [], tool | {"waiting": True}, None)


def test_stream_metrics_and_usage_refusal():
    same("chat_metrics", {}, {}, None, 2, 0.0005)
    same("chat_metrics", {"temperature": 0.5}, {"in": 4}, 0.0025, 1, 0.0015)
    for previous in (None, 42):
        for usage in ({"in": 4}, {"in": 5, "out": 1}, {"out": 2**80, "in": 12}):
            same("token_report", {"in": 5, "out": 1}, usage, previous)
    item = {"type": "extra_forbidden", "loc": ["body", "include_usage"]}
    for detail in ([], [item], [item, None], [item, item | {"loc": "include_usage"}]):
        same("usage_detail", detail, ("include_usage",))
    for state in ("streaming", "done"):
        row = dict(status=state, via="direct", role="assistant", seen=1, updated=2, asking=False)
        same("dialog_marks", row, lambda r: True)


def test_pause_payload_views_and_reminder_intervals():
    call = SimpleNamespace(id="one", name="first", arguments="{}")
    task = SimpleNamespace(rest=[SimpleNamespace(id="two", name="second", arguments="{}")],
                           conn=None, model="model", rounds=1, seen={"b", "a"}, steps=[], index=2, mcp_model_sid=7,
                           mcp_model_target=("a", "b"), parts=1, part_round=False, round_images=["m"],
                           history_end=4, compacted=True, forced=False)
    payload = same("paused_turn", task, call, {}, [], lambda t, key: [2, key] if key == "first" else None)
    assert payload["seen"] == ["a", "b"]
    row = dict(id="id", kind="confirm")
    same("paused_view", row, dict(memory_text="text", secret=True), ("tool",))
    same("paused_view", row, dict(tool="t", secret=True), ("tool", "arguments"))
    due, updates = same("reminder_plan", dict(live=5, muted=5, late=10, recent=20, none=0),
                        {"muted"}, {"live"}, {"recent": (1, 90)}, (100, 2, 20), 3)
    assert due == {"late"} and updates == {"late": (1, 100), "live": (0, 100)}


def test_system_instructions_knowledge_and_model_limits():
    role = dict(name="ё", text="e\u0301\n\n\n\n<a>\u200b")
    labels = "Role {0}", "Project\n", "files", "..."
    same("system_text", "date", "profile", role, "context", "facts", labels, (3, 10, 8, 8))
    same("system_text", "date", "", None, None, "", ("{0}", "", "", "…"), (3, 10, 8, 8))
    same("model_windows", [dict(id="m", context_length=10), dict(id="m", context_length=20), dict(id="x")])
    assert same("knowledge_step", [dict(doc=name) for name in ("b", "a", "b")])["sources"] == ["b", "a"]
    for parts in ("text", [{"type": "image_url"}], [{"type": "text", "text": "words"}]):
        messages = same("knowledge_prefix", [dict(role="user", content=parts)], "head")
        same("request_size", {"messages": messages, "tools": [{"name": "тест"}]})
    same("attachment_groups", [dict(message_id=k, id=n) for n, k in enumerate(["b", "b", "a", "b"])])
    same("dialog_card", dict(id="c", title=None, connection_id=5, model="m", updated=0,
                             protected_used=0, pinned=1, mcp_model_sid=None), "inbox")


def test_printing_escapes_plain_text_and_archive_skips_duplicates():
    def render(text):
        return "<p>" + text + "</p>"

    text = "a\r\nb\rc <img> & \"'\n"
    same("print_chat", [("md", "first"), ("plain", text)], "body {}", render)
    same("print_file", text, "body {}", False, render)
    same("print_file", "file", "", True, render)
    same("export_stem", '.  test/\x00😀' * 40)
    messages = [dict(tools=s) for s in ("[", "null", '[{"files":[{"local_media":"x"},{"local_media":"x"}]}]',
                                         '[{"sid":4,"files":[{"local_media":"missing","aid":"id"},null]}]')]
    local, remote = same("chat_archive_results", messages, lambda mid: ("a", "b", 1, 0) if mid == "x" else None)
    assert len(local) == 1 and remote == [(None, 4, None, "id", None)]


def test_project_entries_preview_and_retention():
    folder = dict(id="d", name="dir", media_id=None, created=2, mtime=3)
    file = dict(id="f", name="one", media_id="m", created=1, mtime=2, mime="x", expires_at=10, ttl_days=3, size=1)
    entries = same("project_entries", "p", [folder, file], {"d": dict(size=1, files=1, folders=0)},
                   "d", False, lambda *_: "svg")
    assert entries[0]["chat_results"] and entries[1]["preview"]["url"].endswith("/preview/f")
    same("project_entries", "p", [file | {"download_name": "two"}], {}, None, True, lambda *_: "")
