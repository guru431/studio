"""Сравнение API 4 с независимыми эталонами исходного дерева Studio."""
from copy import deepcopy
import json
import random
import textwrap

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    # Несколько операций редактируют исходный словарь или накапливают состояние в списке.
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
    assert str(actual.value) == str(expected.value)


def test_manifest_validation_portability_and_preview():
    file = ["file", "a" * 64, 2**63 - 1, 1]
    raw = {"f": [*file, "b" * 32], "БД": ["skip", "sqlite", 0, 0],
           "dir": ["dir", "", 0, 0], "dir/x": file, "dir/a.Log": file,
           "NUL .x": file, "x/COM²": file, "x/link": ["link", "../dir", 0, 1],
           ".git/index": file, "f?": file, "Straße.TXT": file, "окно.": file}
    reasons, revisions = {}, {}
    entries = same("mirror_entries", raw, 100, 1024, ("sqlite",), reasons, revisions)
    assert reasons == {"БД": "sqlite"} and revisions == {"f": "b" * 32}
    for path, entry in [("", file), ("/a", file), ("a", [*file, "Z" * 32]), ("x", ["link", "", 0, 0]),
                        ("x", ["file", "0" * 64, 2**63, 1]), ("x", ["file", "0" * 64, True, 0])]:
        invalid("mirror_entries", {path: entry}, 1, 10, (), {}, {})
    for target, source in [("win32", "linux"), ("darwin", "win32"), ("linux", "linux")]:
        same("portable_entries", dict(entries), target, source)
        same("preview_exclusions", entries, (["dir"], ["f*"]), (["x/link"], ["**/*.log", "strasse.*",
             "dir/[a-b].*", "missing", "**/index"]), target == "win32")
    invalid("portable_entries", {"Maße": file, "MASSE": file}, "win32", "linux")


def test_remote_display_and_addresses():
    same("clean_monitors", [{"id": 31, "width": 32768, "height": 1, "primary": True, "extra": False}])
    for key, value in (("id", True), ("width", 0), ("height", 32769), ("primary", 1)):
        invalid("clean_monitors", [{"id": 1, "width": 2, "height": 3, "primary": False, key: value}])
    for host in ("HOST.X-1", "127.0.0.1", "[::1]", "[::ffff:c000:201]", "[2001:0DB8::abc]"):
        same("terminal_links", {"ssh_uri": f"ssh://User@{host}:00022", "web_url": f"https://{host}:8443/p/~"})
    for bad in ("user@example.org", "127.0.01.1", "example.0xff", "host:0", "[::1]:65536", "host/p?x"):
        invalid("terminal_links", {"web_url": "https://" + bad})


def test_timeline_utf16_boundaries_and_incomplete_steps():
    steps = [{"id": "a"}, {"id": "b"}]
    for cut in (0, 1, 2, 3, 4, 5, True, 2**100):
        timeline = [{"kind": "text", "start": 0, "end": cut}, {"kind": "step", "id": "b"},
                    {"kind": "text", "start": cut, "end": 4}, {"kind": "step", "id": "a"}]
        for parts in (timeline, timeline[:-1], timeline + [timeline[1]]):
            same("timeline_parts", {"timeline": parts}, "А🙂\ud800", steps)


def test_tool_catalog_declaration_filtering_and_collisions():
    def signature(tool):
        return tool["name"] + ":1"

    tool = {"name": "tool.a-1", "inputSchema": {}, "annotations": {"openWorldHint": True, "destructiveHint": 1}}
    same("catalog_inventory", [tool], signature)
    invalid("catalog_inventory", [tool, tool], signature)
    same("catalog_prompt", tool | {"arguments": [None, {"name": ""}, {"name": "k", "required": 1},
         {"name": "key", "description": " привет ", "required": True}]}, 16, 3, 2)
    for name in ("", " Орёл/Ъ  Щука ", "日本語", "а" * 100, "Сервер / № 2"):
        taken = set()
        for _ in range(13):
            taken.add(same("tool_name", name, "Напечатать.Отчёт-Ъ" * 4, taken, 24, 64))


def test_section_schema_filtered_models_and_defaults():
    schema = {"type": "object", "properties": {"model": {"enum": ["a", "b"], "default": "b"},
              "artifact_id": {}, "mask_artifact_id": {"type": "string"}, "seed": {"const": 0},
              "diarization": {"type": "boolean"}}, "required": ["artifact_id", "seed"]}
    fields = {"artifact_id": "image"}
    assert same("section_spec", schema, fields, False, False, True, False) is None
    clean, files = same("section_spec", schema, fields, True, True, True, True)
    assert files["mask_artifact_id"] == "mask" and "default" not in schema["properties"]["diarization"]
    for bad in ({"properties": {"a": None}}, {"required": ["foo"]}, {"required": 1}, {"nan": float("inf")}):
        assert same("section_spec", bad, {}, True, False, False, True) is None
    tool, = same("restrict_tools", [{"schema": clean}], {"a"}, 128, 256)
    args = {}
    same("select_model", tool, args)
    assert args["model"] == "a"
    invalid("select_model", tool, {"model": "b"})
    args = same("media_arguments", "photo", tool, {"ignore": 1}, {"artifact_id"}, (1000000, 64, 80))
    assert args == {"seed": 0, "model": "a"}


def test_mcp_type_checks_and_asr_aliases():
    limits = (10**6, 64, 80)
    for prop, value in (({"type": "boolean"}, 1), ({"type": "integer"}, 3.2), ({"type": "string", "maxLength": 1}, "🙂x"),
                        ({"minimum": 0.0, "maximum": 2.5}, 3), ({"minimum": -0.0}, -1),
                        ({"maximum": 5}, True), ({"enum": [1, 2]}, False)):
        invalid("check_bounds", {"schema": {"properties": {"x\ud800": prop}}}, {"x\ud800": value}, limits)
    tool = {"schema": {"properties": {"diarization": {"type": "boolean"}, "engine": {},
            "model": {"x-studio-asr": {"gigaam": {"diarization": False}}}}}}
    for values in ({"engine": "dictation"}, {"model": "gigaam-v3"}, {"model": "other"}):
        same("asr_options", tool, values)
        same("media_arguments", "transcribe", tool, values, set(), limits)


def test_artifact_tickets_and_private_history_fields():
    aid = "art_" + "1" * 32
    item = {"id": aid, "mime_type": "not-listed", "path": "bad\n", "name": "file",
            "download_path": f"/artifacts/{aid}/content"}
    same("uploaded_artifact", {"structuredContent": item})
    data = {"artifacts": [item, item | {"download_path": "/wrong"}]}
    for result in (data, {"result": data}, {"artifacts": [], "result": data}):
        same("result_files", {"structuredContent": result}, {"image/png"}, 4)
    row = dict.fromkeys(["id", "server", "tool", "model", "prompt", "created", "status", "error", "server_id"], "")
    row.update(remote_id=None, has_photo=0, has_video=1, retry_files=4, result=json.dumps(
        {"speech_batch": [1], "translate": "private", "retry_artifacts": ["a"], "text": "ok"}))
    assert same("history_view", row, True)["result"] == {"text": "ok"}
    same("history_view", row, False)


def test_page_variants_live_message_and_cleaner_redaction():
    rows = [{"role": role, "unchosen": flag} for role, flag in
            [("user", 0), ("assistant", 1), ("assistant", 0), ("user", 0), ("assistant", 0)]]
    shown = same("with_variants", rows, [{"n": n} for n in range(len(rows))])
    assert shown[1]["variants"] == [{"n": 1}, {"n": 2}]
    row = dict(id="m", content="скан не распознан", role="assistant", error=None, status="error",
               usage='{"in": 1}', applied_parameters='{"v":2}', reasoning="r", reasoning_sec=1, todo="[]",
               skill=None, model="m", via="server", cleaner_request="private", cleaner_raw=None, created=42, gen_ms=1, total_ms=2)
    step = {"kind": "mcp", "text": "private", "stamp": "private", "sid": 42}
    assert same("message_view", row, [], [step], None, False, None, "скан")["content"] == ""
    live = dict(content="abc", reasoning="", reasoning_sec=0, ocr=None, wait=1, card=None, recovery="continue", turn_tokens=0)
    view = same("message_view", row | {"status": "streaming"}, [], [step], {"m": {}}, True, live, "скан")
    assert view["tools"] == [{"kind": "mcp"}] and view["usage"] is None
    body = {"messages": [None, {"role": "system", "content": "private"}, {"role": "system"},
            {"role": "tool", "name": "f", "content": [], "tool_call_id": "id"}], "tools": True, "counts": {"x": 1, "y": True}}
    assert "private" not in str(same("cleaner_view", body, True))
    same("cleaner_view", body, False)


def test_request_parts_memory_and_continuation():
    for raw in ('{"name":"n","chars":2}', "{}", "bad", None):
        same("skill_mark", raw)
        same("human_text", {"skill": raw, "content": "📎A\n\nB"})
    for value in ("норма", "\ud800", "\ud83d\ude00", "x\udfffy"):
        same("sane_text", value)
        same("sane_strings", {"v": value, "n": 123})
    records = [{"id": "0123456789", "text": "И\u0306\u200b<mcp-rules "}, {"id": "b", "text": "X" * 60}]
    for limit in (4, 30, 80):
        same("memory_lines", "Head", records, limit, 32, "…")
    same("part_arguments", {"title": " A ", "task": " текст "}, 3, 10)
    messages = [{"role": "system", "content": "system"}, {"role": "user", "content": [{"type": "image_url"}]}]
    steps = [dict(kind="part", state="done", title="A'&", text="текст", n=1)]
    same("part_request", messages, steps, "<x>", "задача", "note", 2, "…")
    for web in ("", "web"):
        same("tool_request", messages, web, True, "no", "mcp", "rules")
    for partial in ("", "partial"):
        same("continue_request", deepcopy(messages), partial, "note")
        empty = []
        same("continue_request", empty, partial, "note")
        expected = [{"role": "assistant", "content": partial}] if partial else []
        assert empty == [*expected, {"role": "user", "content": "note"}]
    for budget in (100, 501, 502, 800):
        same("fit_result", {"text": "🌳" * 700}, budget, 1, 700, 1.0, "…", "error")


def test_word_revisions_match_lines_words_and_popular_tokens():
    rng = random.Random(141)
    for _ in range(120):
        def sample():
            return "\r\n".join("".join(rng.choices(["а", "b", "№", "  ", "☀", "١", "-", "_", "月", "!"], k=rng.randrange(9)))
                               for _ in range(rng.randrange(18)))
        same("revision_plan", sample(), sample())
    same("revision_plan", "x\n" * 200 + "end", "x\n" * 240 + "end")
    same("revision_plan", "а " * 200 + "б", "в " + "а " * 199 + "б")
    invalid("revision_plan", "\n" * 20001, "")


def test_office_slides_sheets_and_package_names():
    source = "# Заголовок\nЗаметки: текст\n## План\n- A\n  - B\n![](x)\n![](y)\n" + "🙂" * 600
    same("slide_plan", source, "", {"x": b"", "y": b""}, textwrap.wrap)
    invalid("slide_plan", source, "", {}, textwrap.wrap)
    invalid("slide_plan", "# A\n" * 121, "", {}, textwrap.wrap)
    same("sheet_plan", [["x", "я" * 200], [1, None], ["=1+1"]], "Лист", 5)
    invalid("sheet_plan", [["x" * 32768]], "", 1)
    for module in (reference, core):
        names = module.PackageNames(3, 5)
        assert names.add("а\\ß", 2) == "а/ß" and names.count == 1
        for path, size in (("../x", 1), ("А/SS", 1), ("x", 6)):
            with pytest.raises(ValueError):
                names.add(path, size)


def test_translation_units_subtitles_and_contiguous_batches():
    parts = [{"n": i, "source": "A" * k} for i, k in [(1, 1), (2, 3), (3, 7), (5, 1), (6, 1)]]
    same("translation_batches", parts, 4)
    for path in ("word/comments.xml", "word/document.xml", "word/header13.xml", "word/logo.png"):
        for rich in (True, False):
            same("office_part", ".docx", path, rich)
    same("run_edits", ["A🙂", "{{na", "", "me}} и {{n}}"], [(2, 10, "X"), (13, 18, "Y")])
    same("layout_unit", " \tА\nБ ", ".docx", [], None)
    text = "1\n00:00:00,000 --> 00:00:02,100\nA <i>Hello</i> there!\n"
    blocks = []
    same("layout_srt", text, blocks, None, False, str)
    assert [b["source"] for b in blocks] == ["A", "Hello", "there!"]
    for module in (core, reference):
        pending = iter([("A", "А"), ("Hello", "привет"), ("there!", "мир!")])
        assert module.layout_srt(text, [], pending, True, str).decode().endswith("А <i>привет</i> мир!\n")
        with pytest.raises(ValueError):
            module.layout_unit("a", ".docx", [], iter([("b", "B")]))


def test_workbook_catalog_index_and_rendered_pages():
    names = ["Лист <1>", 'Лист & "2"']
    index = [(1, "X"), (2, "Y")]
    from xml.etree import ElementTree
    xml = same("workbook_parts", names)[2]
    assert [sheet.get("name") for sheet in ElementTree.fromstring(xml)[0]] == names
    same("table_index", names, index, True)
    invalid("table_index", names, index[:1], False)
    table = "<table><caption>Шапка</caption><tr><th colspan='2'>X</th></tr></table>"
    pages = [{"state": "blank"}, {"state": "layer", "text": table, "n": 12}]
    assert same("table_catalog", pages)[0][1:] == (12, "Шапка")
    for mode in (False, True):
        same("page_text", [("Стр. 1", table, True), ("Стр. 2", "<empty>", False)], mode)


def test_word_bookmarks_and_fragments_preserve_user_text():
    from xml.etree import ElementTree
    from markdown_it.token import Token

    root = ElementTree.fromstring("""<doc xmlns:w="urn:test"><w:p><w:pPr><w:pStyle w:val="Heading 2"/></w:pPr>
        <w:t>Пункт</w:t></w:p><w:p><w:bookmarkStart w:name="one"/><w:t>Калибр</w:t>
        <w:footnoteReference w:id="7"/><w:ins/><w:delText>вчера</w:delText>
        <w:instrText>PAGEREF one</w:instrText></w:p></doc>""")
    for detailed in (False, True):
        assert core.word_content(root, {("footnote", "7"): "x"}, detailed, "{urn:test}") == (
            reference.word_content(root, {("footnote", "7"): "x"}, detailed, "{urn:test}"))
    tokens = [Token(kind, "", nesting, content=s) for kind, nesting, s in (
        ("em_open", 1, ""), ("text", 0, "а"), ("text", 0, "б"), ("em_close", -1, ""), ("text", 0, "в"))]
    same("join_fragments", tokens)
    assert tokens[1].content == "аб" and tokens[1].level == 1
    parts = [dict(state=state, source="abc", text="xyz", sep=sep)
             for state, sep in [("done", " "), ("done", "\n"), ("failed", " "), ("done", "")]]
    assert same("joined_translation", parts) == "xyz xyz"
    same("photo_heads", parts, 9)


def test_single_byte_range_large_bounds_empty_files_and_unicode_digits():
    for header in ("bytes=0-0", "bytes=-0", "bytes=-20", "bytes=21-4", "bytes=1-2,3-4", "bytes=-",
                   " bytes=１-４ ", "bytes=99999999999999999999-", "bytes=-" + "0" * 8000, "bytes=+1-3",
                   "bytes=0-99999999999999999999", "bytes=4-"):
        for size in (0, 3, 10, 2**40):
            same("byte_range", header, size)


def test_playlist_thresholds_download_page_and_resume_visibility():
    d = {"urls": ["https://example.org/a", "https://example.org/b"], "playlist_items": "1,3-6", "trim_end": "00-01-00.1"}
    for query in (d, d | {"playlist_items": "", "full_playlist": True}, d | {"playlist_items": "", "playlist_end": 7}):
        for cap in (0, 9, 10, 11):
            same("download_limit", query, False, cap, 61, 10, 60)
            same("download_limit", query, True, cap, 60, 10, 60)
    job = {"kind": "download", "owner": 9, "created": 33, "download": d}
    info = {"transfers": [{"name": "a"}], "state": "running", "progress": 9, "archive": 1}
    same("job_metadata", job)
    view = same("download_view", "m", job, info, {"running"}, True, True)
    assert view["state"] == "stopping" and view["waiting"] == 1
    same("download_page", view, info, ["a", "b", "c"], [1, 2, 3], {1: {}, 3: {}}, 1,
         ["new", "inherited", "new", "inherited"], lambda s: s == "b")
    assert view["assets"] == [None, 3] and view["transcribable"] == [1] and view["changed_count"] == 2


def test_library_move_rejects_cycles_duplicates_and_deep_paths():
    source = {"a": {"path": "old/A"}, "b": {"path": "old/A/file"}}
    entries = source | {"t": {"path": "target"}, "c": {"path": "taken/A"}}
    assert same("library_move", entries, source, "t", "target/", "old")["b"] == "target/A/file"
    for parent, path in (("b", "old/A/"), ("c", "taken/"), ("t", "t/" * 31)):
        invalid("library_move", entries, source, parent, path, "old")


def test_gallery_metadata_legacy_reports_and_unfinished_sequences():
    row = dict(id="r", model="m", media_id=None, prompt="", source_media_id="s", mcp_job_id="j", server_id="a",
               server="srv", mcp_server="srv", tool="edit_image", created=10.4, status="waiting_gpu", error="",
               photo='{"mask_media_id":"x"}', video='{"arguments":{"seconds": 2,"seed": true}}', state="queued",
               prompt_source="auto", quality="q", smooth=1, progress=50, detail="", seed=None, seconds=4,
               sequence_seconds=12, assembled_seconds=4, mask_media_id=None, route="[9]", kind="k", size="S", strength=0.5)
    active = ("queued", "in_progress")
    same("video_view", row, 2, 13.2, active)
    same("image_view", row, [{"seed_supported": False}], 11.1, 13.2)
    same("asked_prompt", row | {"chain": '[{"kind":"video","prompt":"original"}]'})
    same("upscale_size", 11, 13, 1.5, True)
    invalid("upscale_size", 2000, 1800, 2, True)
    photo = "640×480, 1 шт., seed 42."
    same("mcp_photo_metadata", {"text": photo})
    same("mcp_photo_view", row | {"report": photo})
    for report in ("640x480, 12.5 с (draft), seed 42.", "1x1, 5 с, seed 9007199254740992.", None):
        for finished in (True, False):
            same("mcp_video_view", row | {"report": report, "media_id": "id" if finished else None},
                 3, 18.5, active, finished)


def test_calendar_leap_days_cross_year_hours_and_both_feeds():
    from datetime import date

    day = date(2024, 12, 31)
    for value in ("февраль 2024", "March", "2024"):
        same("relative_dates", "calendar", value, day)
    same("relative_dates", "rates", " tomorrow ", day)
    invalid("relative_dates", "calendar", "0000", day)
    invalid("day_codes", 2024, 2, "0" * 28)
    days = same("day_codes", 2024, 2, "12" + "0" * 26 + "4")
    same("calendar_report", date(2024, 2, 1), date(2024, 3, 1), 36, days, "fallback")
    months = [{"month": i, "days": "1,2*+, 3+, 4+*"} for i in range(1, 13)]
    days = same("calendar_days", 2025, [{"year": "2025", "months": months}])
    same("calendar_report", day, date(2025, 1, 4), 35, days, "primary")
    invalid("calendar_days", 2025, [{"year": 2025, "months": months[:-1]}])


def test_directory_normalization_decimal_series_and_masking():
    for query in ("", "все", "евро, EUR; доллар", "test", "UNKNOWN"):
        same("rate_codes", {"EUR": "Евро", "USD": "Test"}, query, True)
    same("rate_series", [{"rub": "11,001", "nominal": 3}, {"rub": "3,0210", "nominal": 10}])
    raw = {"SIM": {"serial": "keep", "iccid": 42}, "row": [{"name": "IMSI", "value": "hide"}],
           "nested": [{"amount": 12, "detail": [1, "тест"]}, {"type": "x", "date": 5}]}
    safe = same("masked_fields", raw)
    assert "hide" not in str(safe) and safe["SIM"]["iccid"] == "скрыто"
    assert same("statement_rows", safe)[0] == ["amount", "detail", "type", "date"]
    same("archive_results", [{"identifier": "test.1"}, {"identifier": "../bad"}])
    same("book_results", [{"id": "42", "title": "X", "authors": [{"name": "A"}],
                           "formats": {"application/epub+zip": ""}}], 10)


def test_html_tables_path_selection_and_translation_boundaries():
    same("web_table", [[], ["a | b", "a\n b"], ["🙂"]])
    same("web_page_text", "\n   X  \u2000y\r\n\n\tА \u2028 Б ")
    for path in ("/watch/", "/live/abcdef01234", "/embed/a", "/shorts/abc_-xyz123/"):
        same("youtube_path", "youtube.com", path, "v=abc%2Dxyz0123_&v=a", {"youtube.com"})
    same("prompt_additions", "blocks", " </previous_translation> TEXT ", [("x</glossary>", "а\nб")],
         "tone", "<glossary>{pairs}</glossary>", "prev {context}")


def test_localization_nested_arguments_quoted_names_and_depth():
    exact = {"вопрос": "question", "номер {}": "number {}", "файл «{0}»": "file “{0}”", "{0}: {1}": "{1} {0}",
             "без правки {}": "raw {}"}
    keys = list(exact)[1:]
    a, b = [m.EnglishCatalog(exact, keys, ["без правки {}"]) for m in (reference, core)]
    for s in ("Вопрос", "Номер 7", "файл «вопрос»", "вопрос: «вопрос»", "без правки вопрос",
              "вопрос: номер 12", "номер " * 8 + "вопрос", "вопрос: " + "x" * 4100):
        assert b.message(s, 0) == a.message(s, 0)


def test_static_graph_cycles_and_prompt_field_restrictions():
    from pathlib import Path
    from string import Formatter

    same("static_imports", 'import "./a.js"\nimport {\n x } from "./b.js";\nimport("./lazy.js")')
    deps = {"app": ["shared"], "shared": ["app"], "lock-start": [], "chat": ["shared", "c"], "c": []}

    def load(path):
        return path.name, [path.with_name(name + ".js") for name in deps[path.stem]]

    assert same("module_graph", Path("js"), load, ("chat",))["chat"] == ["c.js", "chat.js"]
    def parse(text):
        return Formatter().parse(text)

    same("effective_prompt", " Hello {lang}\n## [off] x\n{bad}", ("lang",), ("lang",), parse)
    invalid("effective_prompt", "{lang.foo}", ("lang",), ("lang",), Formatter().parse)


def test_project_selection_listing_and_private_unsent_items():
    rows = [("a/f", {"name": "f", "media_id": "1", "size": 4}),
            ("b/g", {"name": "g", "media_id": "2", "size": 40})]
    assert same("selected_files", rows, ["a", "a/", "a/f"], 4) == {"a/f": "1"}
    invalid("selected_files", rows, ["a", "b"], 40)
    invalid("selected_files", rows, ["unknown"], 100)
    same("project_listing", rows, "[Ff]*", "a")
    msg = {"id": "f" * 16, "version": 1, "input_text": "input", "text": "safe", "uncertain": True}
    out = same("unsent_messages", [msg, msg | {"actor": 6}, msg | {"text": "\ud800"}, msg | {"attachments": 1}], 5)
    assert len(out) == 2


def test_turn_input_validation_padding_and_combined_budget():
    image = {"data": "YWJjZA=="}
    images = same("turn_images", [image], 4, 4)
    for value in ("", "a=", "==", "AA=A", "a b", "ЯЯЯЯ", "AB===", "A===", "ABCD==="):
        try:
            reference.turn_images([{"data": value}], 10, 10)
        except ValueError:
            invalid("turn_images", [{"data": value}], 10, 10)
        else:
            same("turn_images", [{"data": value}], 10, 10)
    file = {"name": "folder\\ .\x00тест🎄.txt ", "data": "YQ=="}
    assert same("turn_attachments", [file], images, 4, 5)[0]["name"] == "тест🎄.txt"
    for module in (reference, core):
        with pytest.raises(OverflowError):
            module.turn_attachments([file], images, 4, 4)


def test_turn_input_rejects_malformed_fields():
    for image in (None, {}, {"data": None}, {"data": 3}, {"data": b"YQ=="}):
        invalid("turn_images", [image], 4, 4)
        invalid("turn_attachments", [], [image], 4, 4)
    for item in (None, {}, {"name": 3, "data": "YQ=="}, {"name": "a"}, {"name": "a", "data": None}):
        invalid("turn_attachments", [item], [], 4, 4)


def test_exact_report_differences_and_input_types():
    rows = [["A", "1.230", "in"], ["A", "0.235", "out"]]
    report = same("subtotal_report", rows, ["name", "price", "dir"], "price", ["name"], {"dir": "in"}, {"dir": "out"})
    assert report["total"] == "0.995"
    for groups in (["price", "price"], ["x"], None):
        invalid("subtotal_report", rows, ["name", "price", "dir"], "price", groups, {}, None)
    invalid("strict_records", [{"x": False}])
    same("strict_records", [{"x": 17, "y": "-3.14150"}])
    groups = {"A": "0.995", "B": "-1.0", "long": "1" + "0" * 24}
    for model in ({"A": "1", "C": ".2300"}, {"B": 2}, {"A": "1 "}, {"C": 1.5}, None):
        same("group_difference", groups, model)


def test_file_presentation_separates_inline_and_downloads():
    aid = "art_" + "1" * 32
    raw = {"id": aid, "name": "folder\\sample.srt", "path": "out/sample.srt", "mime_type": "text/plain",
           "download_path": f"/artifacts/{aid}/content"}
    for expiry in (None, 42, False, -1, 4102444800):
        data = {"artifacts": [raw | {"expires_at": expiry}], "truncated": True, "text": "OK"}
        result = {"structuredContent": data, "content": [{"type": "image", "mimeType": "image/png", "data": "abc"}]}
        text, inline, files = same("present_files", result, True, {"image/png"}, set())
        assert len(inline) == 1 and files[0][2] == "sample.srt"
        same("present_files", result, False, set(), {"text/plain"})
    same("present_files", {"structuredContent": {"value": "тест"}}, True, set(), set())


def test_file_presentation_uses_metadata_from_the_validated_artifact():
    aid = "art_" + "1" * 32
    valid = {"id": aid, "name": "a.txt", "mime_type": "text/plain", "download_path": f"/artifacts/{aid}/content",
             "path": "out/a.txt", "expires_at": 42}
    malformed = {"id": aid, "path": "out/b.txt", "expires_at": None}
    result = {"structuredContent": {"artifacts": [None, valid, malformed, *[None] * 125, valid]}}
    _, _, [(_, _, _, info)] = same("present_files", result, True, set(), {"text/plain"})
    assert info["path"] == valid["path"] and info["expires_at"] == 42
    _, _, [(_, _, _, info)] = same("present_files", result, False, set(), {"text/plain"})
    assert info == {"mime": "text/plain", "name": "a.txt"}


def test_media_form_compatibility_and_order():
    from types import SimpleNamespace
    from media_options import Edit

    same("check_style", "FontName=Тест 7,Colour=&H01&")
    invalid("check_style", "FontName=X;size=0")
    edit = Edit(operation="join", library_positions=[1, 0])
    same("check_modes", edit)
    for fields in ({"operation": "cut", "library_positions": [], "ranges": "bad"},
                   {"library_positions": [0, 0]}, {"resolution": "8200x40"}, {"length": "00-00-00"},
                   {"audio_only": True, "copy_codecs": True}):
        invalid("check_modes", edit.model_copy(update=fields))
    job = SimpleNamespace(kind="edit", sources=["a", "b"], library_audio=False, edit=edit, download=None)
    same("check_kind", job)
    job.library_audio = True
    invalid("check_kind", job)
