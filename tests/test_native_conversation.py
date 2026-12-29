"""Паритет Rust с исходным деревом без расширения для чата, проектов, MCP и навыков."""
from collections import namedtuple
from types import SimpleNamespace

from studio_native import core


def test_project_names_and_batch_import_without_writes(golden):
    for name in ("", " . ", "Nul", "№", "lPt³.pdf", "conin$", "x\x7f", " x ", " ..abc", "😀" * 182, "a/b", "a\\b"):
        for source in (False, True):
            golden(core.project_name, name, 180, source, track=True)
    golden(core.available_project_name, "ẞ.Txt", {"ss.txt", "ss (2).txt"}, 180, track=True)
    golden(core.available_project_name, "x." + "a" * 25, set("x"), 180, track=True)

    def children(parent):
        return {None: [dict(name_key="a", id="a", media_id=None)],
                "a": [dict(name_key="b", id="b", media_id="m")]}[parent]

    files = [("a/B", 1), ("a/B/c", 3), (" a /c", 2), ("A/c", 4), ("d/e", 0), ("d", 0), ("a/c/f", 3),
             ("bad/", 7), ("bad/one", 2**100), ("d/e/f/g", 2), ("A/CON.txt", 1), ("ß", 2), ("ss", 2)]
    assert golden(core.project_import, files, None, children, 2, 180, 5, track=True) == [
        "exists", "exists", None, "exists", None, "exists", "exists", "invalid", "too_large", "invalid",
        "invalid", None, "exists"]


def test_project_tree_visibility_reparent_and_index(golden):
    rows = [dict(id="f", parent_id=None, name="dir", media_id=None, user_id=2),
            dict(id="g", parent_id="f", name="sub", media_id=None, user_id=1),
            dict(id="h", parent_id="g", name="docs", media_id=None, user_id=1),
            dict(id="a", parent_id="h", name="a.txt", media_id="m", user_id=2),
            dict(id="b", parent_id=None, name="b", media_id="n", user_id=1)]
    assert golden(core.project_reparent, rows, 1, track=True) == [(rows[3], "f")]
    assert golden(core.project_preview, rows, ["чат.docx"], track=True)[3]["path"] == "dir/sub/docs/a.txt"
    sizes = [dict(r, folder="dir", size=12) for r in rows]
    sizes.append(dict(folder="expired"))
    assert golden(core.project_totals, ["dir", "empty"], sizes, {(1, "n")}, track=True)["dir"] == dict(files=1, size=12, folders=3)
    docs = [(0, "One.TXT", "a", 30, None, None, None), (0, "Two.txt", "b", 30, None, None, "bad"),
            (0, "Three.txt", "c", 0, None, None, None), (0, "Four.doc", "d", 22, None, None, None),
            (0, "Five.txt", "e", 4, 1, 0, None)]
    assert golden(core.project_index, docs, 30, {".txt"}, track=True) == dict(pending=1, failed=1, empty=1, unsupported=1)


def test_mcp_pages_truncation_empty_filtered_page_and_repeated_cursor(golden):
    limits = (10, 4, 1, 8)
    for kind, batch in [("tools", [None, {}]), ("prompts", [{"name": "a", "description": "abcde"}, {}]),
                        ("resources", [None, {"uri": ""}, {"uri": "x"}])]:
        for cursor in (None, [], "next", "seen", "x" * 8193, {}):
            for room in (1, 2):
                golden(core.mcp_page, {kind: batch, "nextCursor": cursor}, kind, {"seen"}, room, limits, track=True)
    golden(core.mcp_page, {}, "tools", set(), 4, limits, track=True)
    golden(core.mcp_page, {"tools": [], "nextCursor": "again"}, "tools", set(), 4, limits, track=True)


def test_mcp_texts_count_unicode_bytes_and_only_user_prompts(golden):
    for name in ["name.1", "имя", "a" * 129, "test:1", None]:
        golden(core.mcp_tool_valid, dict(name=name, inputSchema={}), True, track=True)
        golden(core.prompt_valid, name, {"a": "x"}, 1, 1, track=True)
    golden(core.prompt_valid, "ok", {"a": 1}, 2, 4, track=True)
    texts = [dict(type="text", text=t) for t in ("a😀", "б", "\ud800")]
    messages = [dict(role="user", content=t) for t in texts] + [dict(role="assistant", content=texts[0])]
    for n in (1, 3, 5, 7, 8, 20):
        golden(core.mcp_prompt_text, dict(messages=messages), n, track=True)
        golden(core.mcp_resource_text, dict(contents=texts), n, track=True)
    item = dict(title="", description="read", arguments=[], name="start")
    golden(core.mcp_suggestions, [dict(id=4, name="server")], [[item]], track=True)


def test_mcp_offers_name_collisions_limits_and_unified_search(golden):
    tools = [dict(name="web_search_ddgs", inputSchema={}, _meta={"studio/web-search": "ddgs"}, description="😀" * 12),
             dict(name="read.page", inputSchema={}, description=None), dict(name="read:page", inputSchema={})]
    for cap in (2, 4):
        for automatic in (True, False):
            candidates = [(t, True, automatic) for t in tools]
            offers, truncated = golden(core.mcp_offers, "Поиск", candidates, {"mcp_poisk__read_page": 1}, (cap, 27, 24, 64), track=True)
            assert offers[0][-1] is automatic and truncated == (cap == 2)
    golden(core.mcp_accepts_name, [None, dict(name="upload", inputSchema={"properties": {"name": None}})], "upload", track=True)
    rows = [dict(id=i, user_id=1 if i == 2 else None, dialog_default=True) for i in range(6)]
    assert golden(core.mcp_defaults, [5], rows, {0, 3}, 3, track=True) == [5, 1, 4]
    files = [dict(message_id=i, id=i, name="f", size=0, mime="x", media_id="m") for i in range(4)]
    assert [r["id"] for r in golden(core.mcp_candidates, files, files[:1], {1}, 2, track=True)] == [0, 2, 0]


def test_pages_count_chosen_preserve_turn_and_attachment_privacy(golden):
    rows = [dict(id=str(n), role="user" if n % 3 == 0 else "assistant", unchosen=n % 3 == 1) for n in range(8, -1, -1)]
    for since in (None, "0", "3", "7"):
        golden(core.conversation_page, rows, 2, since, track=True)
    golden(core.conversation_title, "\x1d  Заголовок  \u2028строка", 8, track=True)
    golden(core.edited_files, rows, {"1", "3"}, track=True)
    golden(core.edited_files, rows, {"missing"}, track=True)
    groups = [dict(attachment_id=n, id=i, unread=True, state=state)
              for i, (n, state) in enumerate([(1, "failed"), (1, "live"), (2, "failed"), (1, "live")])]
    scans, rescan = golden(core.scan_groups, groups, {"live"}, track=True)
    files = [dict(id=i, name="test", chars=0, kind="document", text=None, media_id="m",
                  source_transcript_id=i, message_role="assistant", mime="text/html", artifact_name="a")
             for i in [1, 2]]
    for protected in (False, True):
        views = golden(core.attachment_views, files, scans, {2}, rescan, {1}, protected, lambda *_: "html", track=True)
        assert ("preview_kind" in views[1]) != protected
        assert views[1]["ocr"] == {"id": 1} and views[2]["rescan"]


def test_summary_skill_budget_and_acknowledgement(golden):
    messages = [dict(role=r, content="x" * 10) for r in ("system", "user", "assistant", "user", "assistant", "user")]
    for target in range(0, 40, 2):
        golden(core.summary_boundary, messages, 5, 2.5, target, 4, lambda i: ("id", "long skill") if i == 3 else None, track=True)
    for candidate in ("", "  ", "да ", "ещё один итог 😀"):
        golden(core.summary_candidate, candidate, "ранний итог", "читал\n\nassistant: да  ", 8, track=True)


def test_resume_tool_names_and_memory_need_unambiguous_prefix(golden):
    data = dict(call=dict(name="a", id="i", arguments="{}"), rest=[dict(name="b", id="j", arguments="x")],
                targets={"a": [3, "read", "files"], "b": [4, "write", "other"]})
    golden(core.resumed_calls, data, {"renamed": (SimpleNamespace(sid=3), "read", "files", {})}, track=True)
    calls = [SimpleNamespace(id="", name="search", arguments="bad"), SimpleNamespace(**data["call"])]
    golden(core.tool_message, calls, "", 3, lambda s: {} if s == "{}" else None, track=True)
    for token in ("[ ABCDEF0 ]", "abcdef", "a", None, 1, "abcdef1"):
        golden(core.memory_target, ["abcdef01", "abcdef11"], token, track=True)
    for text in ("  a\x1cb \n", "😀", "   ", "more than 8"):
        golden(core.memory_entry, text, 8, track=True)
    for args in ({}, {"query": "abc"}, {"query": " x ", "kb_ids": None, "kind": "doc"},
                 {"query": "abc", "kb_ids": [False]}, {"query": "ok", "kb_ids": ["one"]}):
        golden(core.knowledge_arguments, args, 4, track=True)


def test_personal_libraries_no_raw_columns_and_legacy_buttons(golden):
    rows = [dict(id=i, user_id=11, name=name, lang="ru", description="", scope="agents", text=name,
                 quick=1, parts=0, position=i, builtin=name, origin=None, created=0, updated=1)
            for i, name in enumerate(("one", "two", "three", None))]
    for defaults in (True, False):
        assert "user_id" not in golden(core.role_rows, rows, defaults, track=True)[0]
        assert ("text" in golden(core.skill_rows, rows, defaults, False, track=True)[0]) == defaults
    golden(core.role_copies, rows, {1}, 2, track=True)
    golden(core.skill_defaults, rows, {"one"}, True, {"two"}, ("one", "two", "three", "default-3"), track=True)
    assert golden(core.skill_defaults, rows, set(), False, (), None, track=True) == []
    batches = (("one",), ("two",), ("three",))
    actions = [dict(title="1", text="one"), dict(title="custom", text="my text")]
    golden(core.skill_legacy, actions, rows, batches, track=True)
    Button = namedtuple("Button", "key name scope quick")
    buttons = [Button("one", "One", "agents", True), Button("two", "Two", "agents", True)]
    for n in (1, 2):
        for version in ("1", "2", "3"):
            golden(core.skill_extension, buttons[:n], version, False, {(buttons[0],)}, {"ru": set(), "en": {"One"}}, batches, track=True)


def test_owui_model_settings_account_and_attachments(golden):
    for version in ("0.10", "0.13.4", "1.0", "١.٠", "dev"):
        golden(core.owui_version, version, (0, 13), track=True)
    account = dict(id=1, base_url="https://example.test", version="0.13", state="ok", label="work", who_enc="hidden")
    for who in [{}, dict(name="user", email="u@example.test", owui_user_id="x")]:
        assert "who_enc" not in golden(core.owui_account, account, who, None, track=True)
    for folders in (False, True):
        golden(core.owui_lists, [dict(id="a", name="name", title="title")], folders, track=True)
    models = [dict(id="agent:abc"), dict(id="x", info=dict(meta={"hidden": True})), dict(id="m")]
    for lang in (None, "en-US"):
        golden(core.owui_catalog, models, lang, track=True)
    for name in ("agent:abc", "unknown", "x", "m"):
        golden(core.owui_options, models, {"ui": {"tools": []}}, name, track=True)
    for meta in (None, {"name": 9}, {"name": "", "size": 6, "content_type": "audio/mpeg"}):
        golden(core.owui_attachment, dict(meta=meta, filename="foo", collection_name="c"), "file-id", track=True)


def test_owui_answers_use_original_choices_and_snapshot_drops_reasoning(golden):
    questions = [dict(id="a", options=[{"label": "ok"}], allow_other=False)]
    for n in (0, 1, -1, True):
        out = golden(core.owui_answers, questions, {"a": dict(type="option", option_index=n, label="substituted")}, track=True)
        if out:
            assert out["a"]["label"] == "ok"
    golden(core.owui_answers, questions, {"a": dict(type="other", text="answer")}, track=True)
    questions[0]["allow_other"] = True
    golden(core.owui_answers, questions, {"a": dict(type="other", text="answer")}, track=True)
    message = dict(role="assistant", text="answer", files=[dict(name="file", url="private")],
                   tools=[dict(name="read", result=None)], reasoning="private", done=True, error=None)
    shot = golden(core.owui_snapshot, dict(title="chat", messages=[dict(role="system"), message]), track=True)
    assert "private" not in str(shot)


def test_owui_socket_callback_prefixes_heartbeat_and_finished_turns(golden):
    for body in ('{"pingInterval":20000,"pingTimeout":30000}', '[]', '{}', 'x',
                 '{"pingInterval":true,"pingTimeout":1}', '{"pingInterval":600000,"pingTimeout":10}'):
        golden(core.owui_silence, body, 5, 600, 60, track=True)
    for body in ('/other,2[]', '/,23[]', '77["callback"]', '[1]', '["events"]', 'garbage',
                 '["events",{"chat_id":"c","data":{"type":"chat:title","data":"title"}}]'):
        golden(core.owui_frame, body, track=True)
    for kind in ("active", "done", "pending", "title"):
        golden(core.owui_release, dict(type=kind, message_id="m", chat_id="c", active=False),
             {"m": "c", "extra": "", "old": "c"}, track=True)


def test_stream_frames_and_completion_reasons(golden):
    for kind in ("delta", "think", "error", "unknown", "ping"):
        golden(core.chat_event, kind, '«да» "😀\\' + "".join(chr(n) for n in range(32)), track=True)
    for kind in ("wait", "think"):
        golden(core.chat_event, kind, None, track=True)
    for kind in ("source", "part", "done"):
        golden(core.chat_event, kind, {"title": "a", "n": 1}, track=True)
    for ending in ("tool_calls", "length", "stop", None):
        for content in ("", "часть"):
            for mcp in (True, False):
                golden(core.chat_end, ending, False, "\t", content, mcp, True, track=True)


def test_stream_steps_preserve_identity_cache_and_source_privacy(golden):
    steps, encoded = [], []
    tool = dict(kind="mcp", server="s", tool="read", text="private")
    raw, source = golden(core.chat_step, steps, encoded, tool, None, track=True)
    assert '"sid": null' in raw and "sid" not in tool and "text" not in source
    step = dict(kind="part", text="", state="running")
    golden(core.chat_step, steps, encoded, step, None, track=True)
    golden(core.chat_step, steps, encoded, tool, 1, track=True)
    assert steps[-1]["text"] == "" and steps[-1] is not tool
    step.update(state="done", text="summary")
    golden(core.chat_step, steps, encoded, step, None, track=True)
    assert len(steps) == len(encoded) == 3 and "summary" in encoded[1]
    golden(core.chat_step, steps, [], tool | {"waiting": True}, None, track=True)


def test_stream_metrics_and_usage_refusal(golden):
    golden(core.chat_metrics, {}, {}, None, 2, 0.0005, track=True)
    golden(core.chat_metrics, {"temperature": 0.5}, {"in": 4}, 0.0025, 1, 0.0015, track=True)
    for previous in (None, 42):
        for usage in ({"in": 4}, {"in": 5, "out": 1}, {"out": 2**80, "in": 12}):
            golden(core.token_report, {"in": 5, "out": 1}, usage, previous, track=True)
    item = {"type": "extra_forbidden", "loc": ["body", "include_usage"]}
    for detail in ([], [item], [item, None], [item, item | {"loc": "include_usage"}]):
        golden(core.usage_detail, detail, ("include_usage",), track=True)
    for state in ("streaming", "done"):
        row = dict(status=state, via="direct", role="assistant", seen=1, updated=2, asking=False)
        golden(core.dialog_marks, row, lambda r: True, track=True)


def test_pause_payload_views_and_reminder_intervals(golden):
    call = SimpleNamespace(id="one", name="first", arguments="{}")
    task = SimpleNamespace(rest=[SimpleNamespace(id="two", name="second", arguments="{}")],
                           conn=None, model="model", rounds=1, seen={"b", "a"}, steps=[], index=2, mcp_model_sid=7,
                           mcp_model_target=("a", "b"), parts=1, part_round=False, round_images=["m"],
                           history_end=4, compacted=True, forced=False)
    payload = golden(core.paused_turn, task, call, {}, [], lambda t, key: [2, key] if key == "first" else None, track=True)
    assert payload["seen"] == ["a", "b"]
    row = dict(id="id", kind="confirm")
    golden(core.paused_view, row, dict(memory_text="text", secret=True), ("tool",), track=True)
    golden(core.paused_view, row, dict(tool="t", secret=True), ("tool", "arguments"), track=True)
    due, updates = golden(core.reminder_plan, dict(live=5, muted=5, late=10, recent=20, none=0),
                        {"muted"}, {"live"}, {"recent": (1, 90)}, (100, 2, 20), 3, track=True)
    assert due == {"late"} and updates == {"late": (1, 100), "live": (0, 100)}


def test_system_instructions_knowledge_and_model_limits(golden):
    role = dict(name="ё", text="e\u0301\n\n\n\n<a>\u200b")
    labels = "Role {0}", "Project\n", "files", "..."
    golden(core.system_text, "date", "profile", role, "context", "facts", labels, (3, 10, 8, 8), track=True)
    golden(core.system_text, "date", "", None, None, "", ("{0}", "", "", "…"), (3, 10, 8, 8), track=True)
    golden(core.model_windows, [dict(id="m", context_length=10), dict(id="m", context_length=20), dict(id="x")], track=True)
    assert golden(core.knowledge_step, [dict(doc=name) for name in ("b", "a", "b")], track=True)["sources"] == ["b", "a"]
    for parts in ("text", [{"type": "image_url"}], [{"type": "text", "text": "words"}]):
        messages = golden(core.knowledge_prefix, [dict(role="user", content=parts)], "head", track=True)
        golden(core.request_size, {"messages": messages, "tools": [{"name": "тест"}]}, track=True)
    golden(core.attachment_groups, [dict(message_id=k, id=n) for n, k in enumerate(["b", "b", "a", "b"])], track=True)
    golden(core.dialog_card, dict(id="c", title=None, connection_id=5, model="m", updated=0,
                             protected_used=0, pinned=1, mcp_model_sid=None), "inbox", track=True)


def test_printing_escapes_plain_text_and_archive_skips_duplicates(golden):
    def render(text):
        return "<p>" + text + "</p>"

    text = "a\r\nb\rc <img> & \"'\n"
    golden(core.print_chat, [("md", "first"), ("plain", text)], "body {}", render, track=True)
    golden(core.print_file, text, "body {}", False, render, track=True)
    golden(core.print_file, "file", "", True, render, track=True)
    golden(core.export_stem, '.  test/\x00😀' * 40, track=True)
    messages = [dict(tools=s) for s in ("[", "null", '[{"files":[{"local_media":"x"},{"local_media":"x"}]}]',
                                         '[{"sid":4,"files":[{"local_media":"missing","aid":"id"},null]}]')]
    local, remote = golden(core.chat_archive_results, messages, lambda mid: ("a", "b", 1, 0) if mid == "x" else None, track=True)
    assert len(local) == 1 and remote == [(None, 4, None, "id", None)]


def test_project_entries_preview_and_retention(golden):
    folder = dict(id="d", name="dir", media_id=None, created=2, mtime=3)
    file = dict(id="f", name="one", media_id="m", created=1, mtime=2, mime="x", expires_at=10, ttl_days=3, size=1)
    entries = golden(core.project_entries, "p", [folder, file], {"d": dict(size=1, files=1, folders=0)},
                   "d", False, lambda *_: "svg", track=True)
    assert entries[0]["chat_results"] and entries[1]["preview"]["url"].endswith("/preview/f")
    golden(core.project_entries, "p", [file | {"download_name": "two"}], {}, None, True, lambda *_: "", track=True)
