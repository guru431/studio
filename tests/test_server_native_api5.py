"""Контракты API 5 с исходным деревом без расширения."""
from copy import deepcopy
import json
import random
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


def invalid(name, *args):
    with pytest.raises(ValueError) as expected:
        getattr(reference, name)(*deepcopy(args))
    with pytest.raises(ValueError) as actual:
        getattr(core, name)(*args)
    assert actual.value.args == expected.value.args


def test_card_holder_priority_stable_queue_and_separate_devices():
    def entry(i, phase, since, port=None):
        return SimpleNamespace(key=("video", i), gpu=("gateway", port), phase=phase, since=since, kind=str(i))

    jobs = [entry(0, "maybe", 1), entry(1, "busy", 3), entry(2, "busy", 2),
            entry(3, "wait", 4), entry(4, "queued", 4), entry(5, "queued", 1, 80),
            entry(6, "wait", 2, 80), entry(7, "maybe", 5, 443)]
    out = same("card_status", jobs, lambda e: int(e.kind))
    assert out["video", 4] == {"busy": "2", "minutes": 2, "ahead": 2}
    assert out["video", 6]["ahead"] == 1
    assert ("video", 5) not in out
    for times in ([], [None, -1, 0], [1, 3], [8, 2, 5]):
        same("typical_seconds", [(v,) for v in times])


def test_history_views_use_public_fields_and_apply_edits():
    row = dict(id="1", name="А", state="error", model="m", connection_id=2, duration=20, source_media_id="f",
               created=1, finished=5, listen_media_id="l", language="ru", speakers=3, secret="private",
               pages=4, done_pages=3, failed_pages=1, origin="ocr")
    edits = dict(names={"Гость 1": "Гость 3"}, texts={}, speakers={}, speaker_count=None)
    out = same("transcript_view", row, "stage", edits, "Гость {}")
    assert out["speakers"] == 2 and out["edited"] and "secret" not in out
    same("transcript_view", row, "", dict(edits, speaker_count=0), "Гость {}")
    assert "secret" not in same("scan_view", row, "stage")
    row.update(kind="photo", source_lang="auto", target_lang="ru", detected_lang=None, result_lang="ru",
               parts=2, done_parts=1, scan_id="s", scan_shared=0, has_source=1, has_layout=1, mcp_share_blocked=1,
               detail="notice")
    for state in ("error", "cancelled", "done"):
        row["state"] = state
        out = same("translation_view", row, "stage", (None, "текст"), "готово")
        assert out["can_continue"] == same("can_continue", row)


def test_speech_chat_revision_and_first_unfinished_item():
    row = dict(id="1", chat_id="c", chat_created=11, connection_id=4, model="m", text="строка", voice="v",
               voice_name=None, state="done", created=12, finished=13, duration=1, media_id="f", language="ru")
    for states in (["done", "cancelled"], ["done", "working", "queued"]):
        items = [same("speech_view", dict(row, id=str(i), state=state), "detail", i) for i, state in enumerate(states)]
        for full in (False, True):
            out = same("speech_summary", row, items, {"done", "cancelled"}, full)
            assert out["state"] == states[1] and ("items" in out) == full


def test_panel_running_cancel_targets_and_failed_state():
    states = {"failed": "error", "done": "done"}
    for end in (None, 4):
        row = dict(id="a", state="failed", finished=end, created=2, layer_prior=1, name="📑", chat_id="c",
                   kind="edit", model="x", seconds=3, progress=50, title="")
        for section in ("video", "photo", "transcribe", "translate", "ocr", "speech"):
            out = same("history_job", section, row, "", states, "/{}/stop", {"x": "X"}, "слово")
            assert ("cancel" in out) == (end is None)
        same("chat_job", row, (4, "c", 2, "done") if end else None, True)
        same("media_job", "a", dict(row, kind="doctor-download"), row, end, states, 3600)


def test_chains_snapshots_cycles_depth_and_missing_media():
    def image(n, parent, chain=None):
        return dict(id=str(n), media_id=n, source_media_id=parent, mask_media_id=None, prompt="", seed=42,
                    model="m", strength=0.1, size="1", created=1, chain=chain, steps=None)

    parents = {1: image(1, 2), 2: image(2, 1)}
    for limit in (1, 50):
        assert len(same("image_chain", parents[1], parents.get, limit)) == min(2, limit)
    same("image_chain", image(3, 5), parents.get, 50)
    parents[2]["chain"] = json.dumps([{"seed": 0}])
    parents[2]["steps"] = 1
    assert same("image_chain", parents[1], parents.get, 50)[0]["seed"] == 42
    video = dict(image(3, 1), seconds=4, quality="q", prompt_source="text")
    rows = [video, dict(video, id="4", chain="[{}]"), image(5, 9)]
    same("video_counts", rows, parents, lambda _: ["upload"], 50)
    prefix = [{"id": "p"}]
    for row in rows[:2]:
        same("video_chain", row, lambda _: prefix)
        assert len(prefix) == 1


def test_multipart_masks_repeated_fields_bad_utf8_and_size_errors():
    fields = [("text", "🌿".encode(), None, ""), ("image[]", b"A", "a", ""), ("mask", b"M", "m", "")]
    extra = {}
    same("image_fields", fields, extra, ("image", "image[]"), 1, 1)
    assert extra == {"mask": b"M"}
    for bad in (None, fields[0], fields[1], fields[2], ("field", b"\xff", None, ""), ("a'🪶", b"", "a", "")):
        invalid("image_fields", fields + [bad], {}, ("image", "image[]"), 1, 1)
    invalid("image_fields", fields, None, ("image", "image[]"), 0, 1)
    ext = {".ogg": "audio/ogg"}
    sound = ("audio", b"AA", "voice.OGG", "application/octet-stream")
    same("audio_fields", [fields[0], sound], 2, 4, ext, "bad")
    for parts in ([], [sound, sound], [fields[0]]*2, [("audio", b"a", "x", "text/plain")]):
        invalid("audio_fields", parts, 2, 4, ext, "bad")
    invalid("audio_fields", [sound], 1, 4, ext, "bad")
    for mime in ("", "AuDio/WaV; a=b", "video/quicktime", "text/xml"):
        same("audio_type", mime, "voice.ogg", ext)
    docs = [("file", b"ab", "a", "")]*2
    same("document_fields", docs, 2, 2, 4, str.upper)
    for count, maximum, limit in ((0, 1, 4), (2, 1, 4), (3, 2, 4), (2, 2, 3), (2, 2, 1)):
        invalid("document_fields", docs, count, maximum, limit, str.upper)


def test_pdf_plan_and_preview_use_identical_page_order():
    def dimensions(i):
        return 2, 1, 90 if i == 1 else 0

    for operation, spec in (("merge", ""), ("delete", "2,1"), ("rotate", "3,1"), ("spread", "3,2,1"),
                            ("split", "3,1;2–3"), ("split", ""), ("split", "2"), ("text", "1,3"), ("png", "")):
        counts = [3, 2] if operation == "merge" else [3]
        plan = same("pdf_plan", operation, counts, spec, "📄", 10, dimensions)
        same("pdf_preview", operation, plan, True, 90, lambda ref, side=None: (ref, side))
    for op, spec in (("delete", "1-3"), ("split", "1-3;1"), ("spread", "2"), ("rotate", "0")):
        invalid("pdf_plan", op, [3], spec, "doc", 3, dimensions)
    layer = [("α📜", False), ("", True), ("строка", False)]
    same("pdf_info", layer, 220)
    assert same("layer_text", layer, [0, 2], 2) == "α📜".encode()
    invalid("layer_text", layer, [1], 0)


def test_scan_selection_layout_and_tiff_limits():
    for first, last, selected, tiff in ((None, None, "3,2,2", True), (2, None, "", False), (2, 2, "", True)):
        same("scan_numbers", 3, first, last, selected, tiff, 3)
    for first, last, selected in ((None, None, ""), (1, 4, ""), (1, None, "1"), (None, None, "0")):
        invalid("scan_numbers", 4, first, last, selected, False, 3)
    for text in ('[{"layout_type":', '[{"layout_type":1,"text":', '[{"layout_type":1,"text":" 🎨 "}]',
                 '[{"layout_type":1,"markdown":" "}]', '["layout_type"]', "raw"):
        same("layout_only", text)


def test_histograms_and_thumbnail_geometry():
    rng = random.Random(574)
    for _ in range(100):
        same("thumbnail_size", rng.randrange(1, 10001), rng.randrange(1, 10001))
    for bg in (0, 95, 96, 255):
        hist = [0]*256
        hist[bg] = 1000000
        for spots in (0, 7, 8, 100, 10000):
            hist[128] = spots
            same("dark_scan", hist)
            same("scan_contrast", hist, min(bg, 128), max(bg, 128))
            same("blank_scan", hist, 2.0, lambda: hist)


def test_turn_budget_order_and_persistent_skill_prefix():
    docs = [{"id": name, "text": name*length} for name, length in (("x", 80), ("y", 60), ("z", 10))]
    for budget in (None, 12, 50, 100):
        def guess(cut):
            return [{"role": "user", "content": "".join(d["text"] for d in docs if d["id"] not in cut)}]
        same("excerpt_plan", docs, "🤖", budget, guess, 2.0, 3, 10)
    same("system_messages", "role", guess(set()))
    skill = {"text": "📎\nразбор", "name": "План", "parts": True}
    body, mark = same("skill_message", "текст", skill, None)
    same("skill_message", "   ", None, {"skill": mark, "content": body})
    assert same("skill_message", "текст", None, {"skill": "{"}) is None
    same("skill_text", "правила", "\u001c")


def test_tool_descriptions_and_chat_layer_limits():
    spec = {"function": {"description": "Справка", "parameters": {}}, "type": "function"}
    updated = same("knowledge_spec", spec, [{"id": "1", "name": "Курсы"}], "Ищи")
    assert spec["function"]["description"] == "Справка"
    same("spec_tokens", [updated], 2.2)
    same("chat_layer", [("т", False), ("", False), ("🙂", False)], 4)
    same("chat_layer", [("т", False), ("", True)], 0)
    invalid("chat_layer", [("т", False), ("🙂", False)], 3)


def test_waiting_asks_and_refusals_do_not_expose_memory():
    args = same("pending_arguments", {"проверка": 42, "a": ["б"], "b": "👇"*20, "ignored": 3}, 3, 6)
    waiting = same("question_step", {"question": "Где?"}, None, "нет ответа", True)
    same("question_step", {"question": "Где?"}, "там", None, False)
    steps = [waiting, {"kind": "web", "text": "ok"}]
    for view in ({"server": "s", "tool": "ask", "arguments": args}, {"memory_text": "private"}):
        for pending in (True, False):
            step = same("pending_step", view, pending, "отказ", "вызов {0} {1}" if pending else "нет")
            assert "private" not in str(step)
            steps.append(step)
    expired = same("expire_steps", steps)
    assert all("waiting" not in step for step in expired)
    assert same("expire_steps", expired) is None


def test_share_inventory_omits_body_and_includes_records_and_image_digests():
    message = {"text": "private", "files": ["name", 5], "reasoning": "private",
               "images": [{"data": "private"}, {"name": "old"}, None], "attachments": [{"file": "id"}]}
    item = {"segments": ["private"], "records": [{"file": {"name": "a", "file": "1"}}, {}],
            "file": {"name": "file"}, "attachments": [{"name": "source"}]}
    for snapshot in ({"messages": [message]}, {"item": item}, {}, {"item": None, "messages": []}):
        assert "private" not in str(same("share_inventory", snapshot))


def test_html_selection_nested_blocks_attributes_and_limits():
    assert core.Selection.tags() == reference.Selection.tags()
    for module in (reference, core):
        parser = module.Selection()
        parser.start("p", [("class", "x hljs-one language-c++"), ("title", "<&"), ("title", '"')])
        parser.start("a", [("href", "javascript:void(0)"), ("onclick", "bad")])
        parser.start("template", [])
        parser.start("form", [])
        parser.data("private")
        parser.end("template")
        parser.data("строка\r\n\t<&'")
        parser.end("p")
        parser.start("table", [])
        parser.start("td", [("align", "left"), ("colspan", "-5"), ("rowspan", "1000000")])
        actual = parser.finish()
        assert "private" not in actual and "javascript" not in actual
        if module is reference:
            expected = actual
        else:
            assert actual == expected
        with pytest.raises(ValueError, match="large"):
            for _ in range(130):
                parser.start("div", [])
    for body in ("<pre>\n\nline1\n</pre>\n \t\n<p>x</p>", "x\r\n\r\n\r\n\0", "<pre class=x>\r\n</pre>"):
        same("html_block", body)


def test_document_format_denials_and_explicit_names():
    for text in ("Вордом", "Сделай PDF, без Word", "docx\nПДФ", "в DOC", "свой wordpad", "не делай pdf",
                 "Без PDF, нужен Word", "make Word and pdf", "create report.docx", "Save as PDF", "word_count",
                 "format: Word", "создайте в формате ворд", "не нужен PDF\nвыгрузи docx", "2. PDF"):
        same("document_formats", text)
    for text in ("назови файл «1. 🪶.PDF»", "сохрани как a.pdf; имя файла b.pdf", "not save as report.pdf",
                 "имя файла: x.docx, filename=x.docx", "filename: «/test.pdf»", 'file named "name.docx"!',
                 "file named abc.pdf.txt", "filename " + "x"*121 + ".pdf"):
        same("document_names", text)
    for value in ("report .docx", "ок.pdf ", " . /\\ñ  ", "x\0<>\uffff", "  "):
        same("document_title", value)


def test_bridge_ids_completions_and_card_replacement():
    pid, chat = "a"*16, "12345678-1111-2222-3333-444444444444"
    ask, done = {"question": {"ru": "вопрос"}}, {"done": {"ru": "готово"}}
    event = {"project": pid, "chat": chat, "e": {"k": "ask", "kind": "question", "request_id": "id"}}
    assert same("bridge_event", event, {"ask"})
    assert not same("bridge_event", dict(event, project=pid.upper()), {"ask"})
    for key in (chat, "a"*36, "0"*32, "..", 42, "\udfff"):
        same("chat_id", key)
    for path in ("", "a/😀", "d/..", "a\\b", "abcde", "a//b", "\u009f", "\udfff"):
        same("project_path", path, 4)
    for name in ("..", "demo", "a/b", "\ud800", "x"*256):
        same("event_place", "agent", False, name)
    item = {"project": pid, "chat": chat, "ago": 1, "turn": "a-1", "status": "question", "known": True}
    assert same("completion_batch", [item], 1, done, ask)
    for patch in ({"ago": True}, {"ago": -1}, {"known": 0}, {"status": "done"}, {"request_id": ""}, {"turn": "a+"}):
        assert not same("completion_batch", [item, item | patch], 2, done, ask)
    cards = {}
    same("event_card", cards, 2, event, None, 1.0, ask, 2)
    same("check_cards", cards, 2, True, 2.0)
    same("check_cards", cards, 2, False, 2.0)
    for e in (event["e"], {"k": "asked", "request_id": "wrong"}, {"k": "queue", "paused": True, "waiting": True},
              {"k": "asked", "request_id": "id"}, event["e"], {"k": "snapshot", "asks": []}, {"k": "done", "status": "done"}):
        words = same("event_words", e, ask, done)
        same("event_card", cards, 2, dict(event, e=e), words, 3.0, ask, 2)
    assert not cards


def test_project_summary_counts_and_member_views():
    for stamp in (None, True, 0, -0.5, 1.25, float("inf"), "123"):
        same("event_time", stamp)
    pid = "a"*16
    row = dict(pid=pid, name="demo", dir="/repo", code_size_version=3, last_code_bytes=20, available=False)
    for owner, android in ((True, False), (False, False), (True, True)):
        grants = {} if owner else {pid: {"role": "viewer", "expires": 2}}
        result = same("agent_projects", [None, row, dict(row, pid="42")], owner, android, {}, {pid: 2}, grants, 32)
        assert ("dir" in result["items"][0]) == (owner and not android)
    remote = dict(name="origin", ahead=1, behind=0, state="ahead", url="private")
    data = {"github": remote, "git": "ok", "findings": False, "ideas": -1, "modified": float("inf"),
            "remotes": [remote, remote, dict(remote, name="b", state="behind"), dict(remote, name="\n")]}
    result = same("project_status", data, True)
    assert result["remotes"][-1]["state"] == "unknown" and "private" not in str(result)
    same("project_last", {"items": [{"chat": "bad", "modified": 8}], "complete": False})
    holds = dict(tasks=1, asking=2, requests=3, desktop=False)
    for task in (True, -1, 0, 10001):
        same("update_status", {"state": "waiting", "holds": dict(holds, tasks=task)})
    same("update_status", {"message": "err", "state": "invalid"})


def test_agent_chat_drafts_activity_and_title_join():
    import re
    pid = "a"*16
    ids = [f"00000000-0000-0000-0000-{i:012}" for i in range(4)]
    mark = dict(engine="codex", origin="studio", state="open", new_draft=1, created=2, updated=4, project=pid)
    marks = {ids[0]: mark, ids[1]: dict(mark, engine="studio"), ids[2]: dict(mark, state="closed")}
    rows = [dict(chat=key, modified=i+2, project=pid) for i, key in enumerate(ids)]
    access = {"claude", "codex", "studio"}
    for complete in (False, True):
        for studio in (False, True):
            same("agent_chats", {"items": [None, *rows[::2], rows[0], rows[3]], "complete": complete},
                 marks, pid, studio, access)
    model = re.compile("[a-z]+")
    hello = {"pi": {"models": [{"id": "m", "label": "Model"}]}}
    active = dict(rows[0], engine="pi", model="m", running=True, queue_paused=1, queue_remaining=1.5, queue_count=True)
    items = same("agent_activity", {"items": [active, None]}, hello, model, model,
                 [dict(rows[1], revision=3, finished=8)])
    same("activity_titles", items, pid, [dict(row, title="🛠"*501, engine="codex") for row in rows], access)
    assert items[ids[0]]["model"] == "Model" and len(items[ids[1]]["title"]) == 500


def test_studio_cli_budget_and_nested_attachment_restriction():
    from base64 import b64encode
    raw = json.dumps({"messages": [{"text": "OK"}]}).encode()
    chunks = [b64encode(raw[:8]), b64encode(raw[8:])]
    same("cli_payload", chunks, None, len(raw), 3)
    invalid("cli_payload", chunks, None, len(raw)-1, 3)
    invalid("cli_payload", chunks, None, len(raw), 2)
    invalid("cli_payload", [b64encode(b"{}")], None, 10, 3)
    for kind in ("image", "document"):
        data = b64encode(json.dumps({"messages": [], "extra": [[{"type": kind}]]}).encode())
        for module in (reference, core):
            with pytest.raises(PermissionError):
                module.cli_payload([data], "agent", 100, 8)
        same("cli_payload", [data], "vision", 100, 8)
    for kind in (None, "vision", "tools", "text"):
        same("cli_probe", kind, "model", "png")
        same("cli_warning", [{"text": " Blue."}, None], kind)
        same("cli_warning", [{"type": "tool_use", "name": "check", "input": {}, "id": "a"}], kind)


def test_webui_turn_requires_server_flags_and_retains_file_order():
    config = {"features": {"enable_tools": True, "enable_web_search": True, "enable_web_search_confirmation": True,
                           "enable_image_generation": True, "enable_memories": True}, "code": {"interpreter_engine": "local"}}
    ui = {"system": " A ", "webSearch": "always", "tools": ["server:1", "b", "a", 9],
          "params": {"tool_approval_mode": "full"}, "memory": False}
    meta = {"defaultFeatureIds": ["web_search", "image_generation"], "imageModelId": "id"}
    previous = [{"id": "old"}]
    files = [{"id": k, "content_type": v} for k, v in (("x", "image/png"), ("y", "image/svg+xml"), ("old", "text/plain"))]
    for chat in (None, "chat"):
        turn = ("m", "привет", "s", chat, None, "new", "reply", 123)
        body = same("owui_payload", config, meta, ui, turn, previous, files, ("ask", "auto"))
        assert "params" not in body and not body["features"]["web_search"] and body["tool_ids"] == ["b", "a"]
        assert [f["id"] for f in body["files"]] == ["old", "y"]
    same("owui_features", config, dict(meta, capabilities={"image_generation": False}), {})
    same("owui_tool_ids", config, dict(meta, toolIds=[]), ui)
    same("owui_raster", None)


def test_copy_catalog_ownership_and_platform_paths():
    import ntpath
    import posixpath
    pid, root = "a"*16, "b"*16
    row = dict(root=root, pid=pid, name="Demo", folder="projects", match="name", dir="Projects/Demo")
    copy = dict(agent=2, computer="PC", grp=7, root=root, project=pid, name_key="demo")
    other = dict(copy, agent=3, computer="Other")
    groups = same("copy_groups", [copy, other, other])
    same("copy_computers", [copy, other, other], 2)
    for own, shared in ((7, set()), (8, {(2, pid)}), (8, set())):
        same("copy_candidates", {"items": [None, row]}, 2, groups, shared, own, str.lower)
    inventory = same("copy_catalog", {"items": [row]})
    place = same("copy_identity", row)
    for flags, status in (({}, "partial"), ({"complete": 1}, "partial"), ({"complete": True}, "missing")):
        empty = same("copy_catalog", {"items": [], **flags})
        assert core.copy_state(pid, place, empty, ntpath) == reference.copy_state(pid, place, empty, ntpath) == status
    invalid("copy_catalog", {"items": [None]})
    invalid("copy_catalog", None)
    invalid("copy_identity", dict(row, root="x"))
    for path in (ntpath, posixpath):
        assert core.copy_state(pid, place, inventory, path) == reference.copy_state(pid, place, inventory, path)


def test_excel_formats_formula_cache_and_budget():
    from datetime import datetime
    def cell(value, fmt="", kind="n", key="A1"):
        return SimpleNamespace(value=value, number_format=fmt, data_type=kind, coordinate=key)
    row = [cell(1.125, "0.00"), cell(12345.6, "#,##0.0"), cell(-5, "0000"), cell(12.5, "0000"), cell(-12.5, "0000"), cell(0.125, "0%"), cell(True),
           cell(datetime(2024, 1, 2, 4, 5), "dd.mm.yyyy hh:mm"), cell(None), cell("=x"), cell(2.5, "general")]
    for formatted in (True, False):
        same("excel_row", row, None, "лист", len(row), formatted)
    assert same("excel_row", [cell(12.5, "0000"), cell(-12.5, "0000")], None, "", 2, True)[1] == ["0013", "-0013"]
    same("excel_row", [], None, "", 1, True)
    invalid("excel_row", row, None, "Лист", 1, False)
    formulas = [cell("=0", "", "f", f"A{i}") for i in range(12)]
    for module in (reference, core):
        with pytest.raises(ValueError) as error:
            module.excel_row([cell(None)]*12, iter([formulas]), "x", 12, True)
        assert "A9:" in str(error.value) and "A10" not in str(error.value)


def test_sheet_text_keeps_one_line_per_row_with_and_without_limit():
    rows = [("A\tB", 1, ["x\r\nу", "a\tb"]), ("A\tB", 2, ["c"]), ("B", 1, ["d"])]
    first = "A B [1] x у\ta b"
    assert same("sheet_text", rows, 1) == first + "\nB [1] d"
    assert same("sheet_text", rows, None) == first + "\nA B [2] c\nB [1] d"


def test_presentation_order_notes_and_epub_deduplication():
    paths = ["ppt/slides/slide10.xml", "ppt/slides/slide2.xml", "ppt/slides/slide1.xml.bak"]
    pages = same("slide_paths", paths)
    links = [("a", "slides/slide10.xml"), ("b", "slides/slide2.xml")]
    for ids in (["a", "b"], ["a", "missing"], []):
        same("slide_order", pages, links, ids)
    same("slide_notes", {"ppt/notesSlides/n.xml", "else.xml"},
         [("a/notesSlide", "../notesSlides/n.xml"), ("a/notesSlide", "../../else.xml")])
    same("epub_pages", "book/doc.opf", {"a": "x%20y", "b": "x y"}, ["b", "a", "b"])
    invalid("epub_pages", "doc.opf", {}, ["a"])
    header = same("book_header", None, ["Автор", None, "🖋"])
    for body in ("\f", "a\fb\f", "abc", ""):
        same("reading_text", body, header, True, 18, 30)
    invalid("reading_text", "", "", False, 0, 30)


def test_message_metadata_and_minutes_plain_text():
    import struct
    props = bytes(32) + struct.pack("<IIQ", 0x0e060040, 0, 100) + struct.pack("<IIQ", 0x00390040, 0, 456)
    for end in (15, 47, 48, 63, 64):
        same("sent_micros", props[:end])
    same("attachment_folders", [["other"], ["__attach_version1.0_2"], ["__attach_version1.0_2", "x"]])
    same("mail_text", {"From": "a", "Subject": "Тема"}, "body")
    same("mail_files", [(None, b"x"), ("bad", "x"), ("name", b"y")], str.upper)
    same("minutes_plan", "Встреча", ["Обзор", "Решения"], [["a\x01b", "x\ufffe"], []])


def test_media_output_redaction_byte_boundaries_and_partial_reads():
    for data in (b"one\r\ntwo\nx", b"\n\nx", b"z"*7000, b""):
        same("worker_lines", data)
    same("worker_line", b"\x1b[34mtest\x1b[0m\xff")
    for line in ("Команда: /work/convert key", "HTTP Error 403: Unsupported URL", "No space left on device",
                 "ERROR: [youtube] Sign in to confirm you’re not a bot", "[DRY-RUN] /run/task", "larger than max-filesize"):
        same("youtube_login", line)
        same("extraction_error", line)
        for event in (True, False):
            result = same("worker_output", line, ("/run", "/work"), ["key"], event, 0)
            assert "key" not in str(result) and "/work" not in str(result)
    same("worker_output", "я"*3002, [], [], False, (1 << 20)-3)


def test_media_target_paths_and_archive_limits():
    for path in ("a/b", "a//b", "/a", "../a", "a\\b", "a/.x", "я"*96, "a/"*12+"a", "a\ud800b"):
        same("library_path", path)
    for op in ("mix", "join", "copy"):
        same("media_targets", ["a/b/c.wav", "a/d/c.wav"], {"operation": op, "library_positions": [3, 0]}, False)
        same("media_targets", ["name"], {"operation": op}, True)
    for bad in ("/a", "../x", "a/../x", "a\\b"):
        invalid("media_targets", [bad], {}, False)
    same("download_profile", {"download": {"cookies": True, "reuse": True, "url": "a"}})
    same("download_records", [(2, "c"), (1, "b"), (2, "c"), (2, "a")])
    same("media_reserve", [("cookies", 0), ("edit", 9), ("running", 5)], 10, 2, 15)
    for value in ("+1", "0", "012", "９", "21", "999999999999"):
        same("archive_limit", value, 20)


def test_voice_samples_drafts_range_and_wav_bytes():
    for fields in ({"start": "1.5", "end": "6"}, {}, {"start": "  0.1 "}):
        same("sample_range", fields, 4.5, 60.)
    for fields in ({"start": "-1"}, {"end": "NaN"}, {"start": "bad"}, {"end": "61"}, {"end": 0}, {"end": False}):
        invalid("sample_range", fields, 4.5, 60.)
    invalid("sample_text", " \t", 20)
    same("sample_text", "  📢 ", 1)
    old = {"first": dict(media_id="a", duration=8., created=1.)}
    first = SimpleNamespace(id="first", text=" A ", upload=None)
    second = SimpleNamespace(id=None, text="Б", upload="token")
    args = old, None, lambda token: ("b", 9.), lambda: "second", lambda: 5., 30
    same("sample_plan", [first, second], *args)
    invalid("sample_plan", [first, first], *args)
    invalid("sample_plan", [second, second], *args)
    for width in range(1, 5):
        for channels in (1, 2):
            same("clean_wav", 8000, 4001, width, channels, True, lambda n: bytes(n*width*channels))
    invalid("clean_wav", 8000, 3999, 1, 1, True, bytes)
    invalid("clean_wav", 8000, 4000, 2, 1, True, bytes)


def test_generation_seeds_and_video_instructions():
    for module in (reference, core):
        draws = iter([1, 1, 3])
        assert module.series_seeds(None, 2, "seed", lambda _: next(draws)) == [1, 3]
    for vary in ("seed", "strength"):
        same("series_seeds", 2**32-1, 3, vary, lambda _: 0)
    for level in (79, 80, 175, 176):
        same("motion_prompt", "  идти ", 640, 480, level, 4, lambda *args, **kw: None)
    invalid("motion_prompt", "a"*4000, 1, 2, 100, 4, lambda *args, **kw: "x")
    restoration = {"none": "none"}
    same("face_graph", "a", "b", {"target_indices": "1, 2"}, "out", restoration)
    for opts in ({"face_index": True}, {"restore": "bad"}, {"target_indices": "20,"}):
        invalid("face_graph", "a", "b", opts, "out", restoration)


def test_chat_stats_midnight_unknowns_project_ids_and_prior_pages():
    from datetime import timedelta, timezone
    zone = timezone(timedelta(hours=3))
    rows = [dict(created=stamp, project_id=i, model=model, usage=json.dumps(usage), gen_ms=ms)
            for i, stamp, model, usage, ms in [(1, 0, "a", {"in": 2, "out": 1}, 4),
                                                (2, 1, None, {"in": "?"}, None),
                                                (3, 5, "a", {"out": 7}, None),
                                                (3, 76000, "z", {}, 20)]]
    for by in ("model", "project"):
        same("chat_stats", rows, {1: "A", 2: "A"}, by, zone)
    steps = [{"kind": "page", "url": "a", "secret": "x"}, {"kind": "page", "refused": True},
             {"kind": "web", "query": "q", "waiting": True}]
    messages = [dict(row, unchosen=i == 1, status="streaming" if i == 2 else "done",
                     role="assistant", tools=json.dumps(steps)) for i, row in enumerate(rows)]
    result = same("prior_dialog", messages, [{"name": "a", "id": 8, "state": "working"}],
                  {"page": ["url"], "web": ["query"]}, ("working",))
    assert result["count"] == 3 and result["tokens"] == 3
    assert result["sources"] == [{"kind": "page", "url": "a"}]


def test_dialog_file_indices_and_version_groups_preserve_chronology():
    row = dict(name="Отчёт.txt", mime="text/plain", artifact_name=None, mid="a",
               created=1., order_id=1, message_id="m")
    rows = [dict(row, name="отчёт (2).txt", created=2., mid="b"), row]
    steps = [None, {"files": [None, {"local_media": "c", "name": "Отчёт.txt", "mime": "application/json"}]}]
    messages = [dict(id="r", tools=json.dumps(steps), rowid=3, created=2.)]
    file = dict(name="a", mime="image/png", media_id="a", size=22)
    result = same("dialog_files", [file], [], "d", messages, lambda step: step.get("files"))
    assert result[-1]["url"].endswith("/files/1/1")
    groups, more = same("session_versions", rows, messages, 5)
    assert same("version_list", groups, more)["items"][0]["versions"] == 3
    for before, after in ((None, None), ("a", "c"), ("a", "bad")):
        same("version_pair", groups, "c", before, after)
    same("session_versions", rows, messages, 1)
    groups, _ = same("session_versions", [dict(row, mime="image/jpeg")], [], 1)
    assert same("version_pair", groups, "a", None, None)[-1] == []


def test_mcp_settings_reset_consent_only_for_changed_fields():
    row = {"mcp_ids": "[1]", "mcp_off": "[2]", "mcp_tools_off": '{"on": {"1": ["A"]}}'}
    for ids, off, tools, on in ((None, None, None, None), ([1], [1, 2], None, None),
                                ([2], [1, 2], {"3": ["b", "a", "a"]}, None), ([], [], {}, {})):
        result = same("mcp_patch", row, ids, off, tools, on, "on", 10)
        same("tool_state", result.get("mcp_tools_off", row["mcp_tools_off"]), "on")
    invalid("mcp_patch", row, None, [2, 2], None, None, "on", 10)
    for ids in (5, [True], [[], 1], ["1"], [2, 2]):
        invalid("mcp_patch", row, ids, None, None, None, "on", 10)
    for tools in ([], {"1": None}, {"1": "a"}, {"1": [42]}, {"01": ["x"]}, {"1": ["A", "B"]}, {"1": ["a b"]}, {"1": ["я"]}):
        invalid("tool_names", tools, 1)
    raw = json.dumps({"server_id": 1, "stamp": "private", "arguments": {}, "voice_id": "v", "tool": "ask"})
    assert "stamp" not in same("media_source", raw, True)


def test_mcp_legacy_document_and_local_preview_fields():
    tools = {"pdf_merge": (".pdf",)}
    for path in ("out/name.pdf", "out/a (2).pdf", "out/тест.PDF", "out/a/b.pdf", "out/invalid.txt",
                 "OUT/name.pdf", "out/../x.pdf", "out/x\ty.pdf"):
        same("valid_output", path, "pdf_merge", tools)
        for end in ("", " — PDF", " (12 Б)", "\nline"):
            same("document_result", "pdf_merge", "Готово: " + path + end, tools)
    files = [None, {"name": "r"}, {"local_media": "x", "name": "x", "mime": "pdf"}]
    same("chat_previews", {"files": files}, lambda name, mime: mime)
    same("consent_view", {"1": "a", "2": "no:b", "3": "old"}, [(1, "a"), (2, "b"), (3, "new")], "no:")


def test_word_markdown_plan_tables_lists_links_and_line_breaks():
    from markdown_it.tree import SyntaxTreeNode
    from chat_documents import PARSER

    text = ("# Заголовок\n\n> Курсив *и* **жирный**\n\n3. [Текст **ссылки**](https://example.test)\n"
            "   - ~~вложение~~\n\nСтрока  \nдве\nтри `x`\n\n---\n\n~~~python\nprint(0)\n~~~\n\n"
            "| A | B |\n|---|---|\n| строка | *текст* |")
    nodes = SyntaxTreeNode(PARSER.parse(text)).children
    assert core.reply_word(nodes) == reference.reply_word(nodes)
    wide = "|" + "A|"*21 + "\n|" + "---|"*21 + "\n"
    nodes = SyntaxTreeNode(PARSER.parse(wide)).children
    for module in (reference, core):
        with pytest.raises(ValueError, match="table width"):
            module.reply_word(nodes)


def test_preview_references_rewrite_aliases_and_reject_outside_paths():
    def run(module):
        refs = module.ImageReferences("a/b", 100, 2, 4, (".png", ".jpg"))
        out = []
        for url in ("/a.png", "https://example.test/b.jpg", "../x.png", "../%78.png", "../../../y.png",
                    "q%00.png", "q%FF.png", "q\\z.png", "ф.jpg", "x.png", "ф.jpg#2", "ф.jpg#3", "ф.jpg"):
            out.append(refs.rewrite("img", [("src", url), ("hidden", None), ("title", '<&"')], "<img/>"))
        out.append(refs.rewrite("a", [("href", "../x.png"), ("data-studio-visualization-href", "old")], "<a>"))
        return out, refs.mapping()
    out, paths = run(core)
    assert (out, paths) == run(reference)
    assert list(paths) == ["a/x.png", "a/b/ф.jpg"]
    assert out[-1].endswith('href="#">')


def test_storage_catalog_limits_types_and_timestamps():
    for value in ("a/b", "/a//./b", "", "a/"):
        same("storage_path", value, True, 12)
    for value in ("a/../b", "\0", "a\\b", "\ud800", None):
        invalid("storage_path", value, False, 8)
    for value in (True, -3, 0, 0.1, 8640000000000, 8640000000001, float("inf")):
        same("file_timestamp", value)
        same("storage_size", value)
    entries = [None, {"name": "a/b"}, {"name": "Папка", "dir": True, "files": 4, "folders": True},
               {"name": "a", "size": 20, "mtime": -1, "expires_at": "bad", "created": 2.5}]
    for row in entries[1:]:
        same("storage_name", row["name"], 4)
        same("storage_entry", row, row["name"])
    same("storage_listing", {"entries": entries, "zip_exclude": True}, "root", 255, 2)


def test_preview_kinds_and_history_next_record():
    media, text = {".png": "image/png"}, {".md", ".txt"}
    for name, mime in (("x.PNG", "text/plain"), ("p.svg", "application/octet-stream"),
                       ("x.pdf", "application/pdf"), ("q.md", "unknown"), ("page.htm", "text/html")):
        same("preview_kind", name, media, text)
        same("local_kind", name, mime, media, text)
        same("stored_preview_kind", name, mime, media, text)
    row = dict(id="1", title="Hello\n test ", section="speech", size=22, created=2., protected=1,
               download_name="test.txt", mime="text/plain", delete_ids='["a/b", "ф"]')
    same("local_files", [row, dict(row, id="2")], "speeches", 1, 6, media, text)


def test_share_snapshot_excludes_private_fragments_and_updates_the_same_image():
    changes = [None, {"path": "a", "patch": "b", "truncated": True, "id": "secret"}]
    same("shared_changes", changes)
    message = dict(role="assistant", text="текст", id="id", steps=[{"changes": changes, "id": "secret"}],
                   images=[{"name": "img", "index": 1, "path": "secret"}, {"name": "other", "index": True}])
    messages, wanted = same("agent_messages", [[None, message], [{"role": "user", "text": "first"}]])
    assert len(wanted) == 1 and "secret" not in str(messages)
    wanted[0][0]["data"] = "image"
    assert messages[-1]["images"][0]["data"] == "image"
    row = dict(role="user", status="done", skill='{"name":"a","chars":6}', content="secret\n\nuser")
    step = {"kind": "knowledge", "hits": [{"doc": "d", "n": 1, "text": "secret"}, {"doc": "d", "n": True}]}
    shown = dict(content="secret", reasoning="secret", tools=[step], skill={"name": "a"}, error=None, todo=None)
    out = same("shared_message", row, shown, [{"media_id": "id", "name": "f", "kind": "document"}], False)
    assert "secret" not in str(out) and out["text"] == "user"


def test_public_records_drop_internal_identifiers():
    row = dict(start=1, end=2, speaker="A", text="hello", system=True, internal="secret", n=1, state="done")
    same("shared_segments", [row])
    same("shared_pages", [row])
    original = same("original_translation", [{"source": "a", "sep": "-"}, {"source": "b", "sep": "!"}])
    assert original == "a-b"
    langs = dict(detected_lang="de", source_lang="auto", result_lang=None, target_lang="ru", scan_id=None)
    same("shared_translation", langs, original, "перевод")


def test_search_results_and_exact_page_cut_behavior():
    url = "https://example.test/a"
    rows = [{"url": url, "title": "О книге", "highlights": [" фрагмент ", 1], "publishedDate": "2024-01-02T03:04:05"},
            {"url": url, "snippet": "я"*1400}]
    same("exa_results", "q", {"results": rows}, 10)
    same("exa_results", "q", {}, 10)
    bad = [None, {"url": "javascript:1"}, {"url": "https://a b/"}, {"url": "https://u@a/"}]
    assert not same("exa_results", "q", {"results": bad}, 10)["results"]
    for code, tag in ((401, ""), (403, "CRAWL_BUDGET_EXCEEDED"), (402, "ROBOTS_FILTER_FAILED"), (429, 1)):
        same("exa_error", {"tag": tag}, code, "auth")
    rows += [None, {"url": "https://user@example.test/"}, {"url": "a b"}, {"url": "http://["}]
    assert len(same("ddgs_step", "q", {"provider": "ddgs", "results": rows}, 10, 100)["results"]) == 2
    for limit in (1, 2, 3):
        data = {"results": [{"title": "З", "text": "а🗂"}]}
        a = same("exa_page", data, url, limit, "…")
        b = same("direct_page", url, "З", "а🗂", limit, "…")
        assert a["text"].endswith("…") == (limit <= 2)
        assert b["text"].endswith("…") == (limit < 2)
    for statuses in (["bad"], [{"status": "error", "error": {"tag": "CRAWL_NOT_FOUND"}}], []):
        invalid("exa_page", {"statuses": statuses}, url, 5, "…")
    for data in (None, [], {"results": "bad"}, {"results": [None]}, {"results": [42]}):
        assert not same("exa_results", "q", data, 10)["results"]
        invalid("exa_page", data, url, 5, "…")
    assert same("exa_page", {"results": [{"title": [], "text": 1}]}, url, 5, "…")["title"] == ""


def test_playlist_metadata_translated_captions_and_truncation():
    for message in (b"HTTP Error 429", b"private", b"\xffnot a bot", b"none"):
        same("yt_words", message, ("private",))
    for n in (1, 30, 40):
        same("playlist_view", {"entries": [{"title": "t"}]*n})
    same("playlist_view", {"entries": [None, {"playlist_count": 31}]})
    info = {"duration": 3700.1, "availability": "public", "live_status": "is_upcoming", "uploader": "test",
            "formats": [{"acodec": "none"}, {"acodec": "aac"}], "automatic_captions": {"de-orig": [{"url": "?tlang=ru"}]}}
    same("video_details", info, "url")
    same("timed_track", info, "de-orig", True, "text", "srt")
    same("youtube_result", info, "v", "url", "de-orig", "🤔  текст", 3)


def test_table_tool_requires_a_unique_document_in_user_context():
    first = '<document name="x&amp;y">\n1\n</document>'
    second = first.replace("1", "2")
    rows = [{"name": "x&y", "text": str(i)} for i in (1, 2, 1)]
    parts = same("table_documents", [{"role": "assistant", "content": second},
                                     {"role": "user", "content": [{"type": "text", "text": first}]}])
    assert same("visible_tables", parts, rows) == {"x&y": "1"}
    assert not same("visible_tables", parts + [second], rows)
    for raw in ("A", "['A', 'B']", "[", None, ["A"], "[" + "x"*512):
        same("group_columns", raw)


def test_pdf_block_unicode_and_unclosed_tags():
    rng = random.Random(211)
    tokens = ["<pre>", "<pre class=x>", "</pre>", "<prelude>", "<pre\u0301>", "<pre2>", " ", "\0", "🔥", "\r",
              " \t", "\u001c", "\n", "\r\n", "a", "<div>", ">\n", "\n\n"]
    for _ in range(250):
        same("html_block", "".join(rng.choices(tokens, k=50)))
