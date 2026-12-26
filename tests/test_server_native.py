"""Контракт между сервером и собранной библиотекой. Эталон не поставляется с релизом."""
import json
import math
import random
from array import array

import pytest

import knowledge
import mcp_client
import table_analysis
from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    assert getattr(core, name)(*args) == expected
    return expected


def test_rank_preserves_float32_ties_dimension_changes_and_batch_boundaries():
    rng = random.Random(192)
    vectors = []
    for i in range(610):
        values = [rng.uniform(-1, 1) for _ in range(32)]
        vectors.append((i, same("pack", values, math.hypot(*values))))
    # Новые размеры в первых двух пачках не должны скрыть последний фрагмент.
    query = vectors[-1][1]
    mixed = [(id_, raw if id_ % 2 else raw[:16]) for id_, raw in vectors]
    assert same("nearest", query, mixed, 30)[0] == 609
    assert same("nearest", bytes(len(query)), vectors, 30) == list(range(609, 579, -1))
    # Потеря единицы при обычном суммировании поменяла бы порядок этих двух.
    q = array("f", [1, 1, 1]).tobytes()
    rows = [(1, array("f", [1e30, 1, -1e30]).tobytes()), (2, bytes(len(q)))]
    assert same("nearest", q, rows, 2) == [1, 2]
    assert [i for i, _ in same("fuse", [[3, 5], [5, 3]], 60, 2)] == [3, 5]
    assert knowledge._pack([0, 0, 0]) == bytes(12)
    for invalid in ([], [True], [None], [1, float("inf")], [float("nan")], [10**400], ["3"]):
        with pytest.raises(knowledge.SourceError):
            knowledge._pack(invalid)
    with pytest.raises(ValueError):
        core.nearest(query, [(42, b"bad")], 30)


def test_unicode_boundaries_fts_phrases_and_translation_roundtrip():
    rng = random.Random(188)
    atoms = ["\r\n", " ", "  ", "\n\n", "。", "…", "!", "</TR>", "🔖", "\t", "\u2000", "行", "ёж", '"', "AI", "а_1"]
    for _ in range(180):
        text = "".join(rng.choices(atoms, k=28)).strip()
        n = rng.randrange(1, 21)
        pieces = same("split_translation", text, n)
        assert "".join(body + separator for body, separator in pieces) == text
        same("translation_tail", text, n, 2)
        same("repeats", text, text)
        same("chunks", text, n, rng.randrange(n))
        same("fts_query", text, 8, False)
        same("fts_query", text, 32, True)
    same("glossary_indices", "said ai имя_имя договора", ["ai", "имя", "договор", ""], 4)
    assert same("parse_numbered", "[①] заголовок\n[１] первый\nдополнение\n[2] ☀", 2) == ["первый дополнение", "☀"]
    assert same("parse_numbered", "[1] первый\nлишняя строка", 1) is None
    same("numbered", ["Текст\n с пропуском", "Вторая  строка"])


def test_ocr_requires_two_other_pages_and_respects_protected_lines():
    wrong, right = "вернoе слово", "верное слово"  # латинская o
    fenced = "\x60\x60\x60txt\n" + wrong + "\n\x60\x60\x60\n"
    pages = {1: fenced + wrong + "\r\n" + right, 2: (right + "\n") * 2}
    assert not same("reconcile", pages, [1])
    pages[3] = right
    assert same("reconcile", pages, [1]) == {1: fenced + right + "\r\n" + right}
    assert not same("suspect_words", fenced + "- " + wrong)
    assert same("suspect_words", wrong)
    same("preserves_lines", "a\r\nb", "a\u2028дополнение\nb")
    same("garbled_chars", "(cid:23) \ufffd\ue011\U00100001")
    same("alnum_count", "ёж 45 _ + Ω⑩")
    same("repeated", ("Первая строка\n" * 8))
    same("correct_heading", "НОВЫЙ ПЛАН СДАЧИ РАБОТ", "Новый план сдачи забот")


def test_records_dates_and_locations_follow_original_lines():
    for value in ("01.01.２０２３", "01.01.٢٠٢٠", "٣/٣/٢٠٢١", "01/2/2024", "29.02.1900",
                  "29.02.2000", "2026-03-01T10:21", "1.1/2024", "1/13/2020"):
        same("table_day", value)
        same("dated", value)
    text = ("Лист [1] Срок\tСовещание\nЛист [2] 03.03.2026\t05.03.2026\n"
            "Ожидается до 2026-05-21\r\nВстреча в пятницу 21.05.2027\u2028Срок 09.08.2027")
    for mode in (False, True):
        for who in ("", "срок"):
            same("record_dates", "Отчёт.xlsx", text, text.casefold(), mode, who, "")
    assert same("record_hits", text, text.casefold(), "срок", 1) == (2, [(0, 9, "Лист [1] Срок\tСовещание")])
    same("record_hits", "Straße\nSTRASSE", "strasse\nstrasse", "ss", 3)
    same("sheet_rows", text + "\nИтоги [5] Да\tНет\t", 2)


def test_row_filters_keep_decimal_precision_and_first_group_order():
    rows = [["Большая", "1,23"], ["малая", "1,23000000000000000000001"], ["Большая", ""], [""]]
    bounds = table_analysis.conditions([{"column": 2, "op": "number_gt", "value": "1,23"}], 2)
    assert same("filter_rows", rows, bounds, table_analysis.number) == [1]
    same("filter_rows", rows, [(0, "contains", "ая"), (1, "ne", "")], table_analysis.number)
    same("groups", rows, [0])
    assert same("groups", [["a"], ["b", ""]], [1]) == [(["—"], [0, 1])]


def test_chat_sizes_count_characters_and_replace_media_for_summary():
    messages = [{"role": "user", "content": [{"type": "text", "text": "Я🎯"},
                                              {"type": "image_url", "image_url": {"url": "private"}}]},
                {"role": "assistant", "content": None, "tool_calls": [{"function": {"arguments": "{}"}}]}]
    assert same("message_size", messages) == (4, 1, False)
    assert "private" not in same("summary_transcript", messages)
    assert same("text_parts", [0, 8, 1], 4, 3) is None
    assert same("text_parts", [0, 8, 1], 4, 4) == 4


def test_limits_hold_before_json_parsing_and_audio_header_decoding():
    for k in (0, 1, 31, 32, 33, 65568):
        frame = "🚀" + "," * k + "a" * 70000
        assert same("frame_within_budget", frame, k)
        assert not same("frame_within_budget", frame + "{", k)
    same("mp3_offset", b"ID3\x04\x00\x10\x00\x00\x01\x00")
    same("mp3_header", b"\xff\xff\xff\xff\xfb\x90\xc0")


def test_sse_all_boundaries_and_partial_utf8():
    raw = (':ping\r\nevent: message\r\ndata:  {"id": 13,\r\ndata: "text":"ёж"}\r\n\r\n'
           'data: 1\r\rdata: 2\n\ndata: incomplete').encode()
    expected = ['{"id": 13,\n"text":"ёж"}'.encode(), b"1", b"2"]
    for engine in (reference, core):
        for i in range(len(raw) + 1):
            events = engine.Events()
            assert events.feed(raw[:i]) + events.feed(b"") + events.feed(raw[i:]) == expected


def test_rpc_containers_numbers_and_prefix_match_cpython():
    value = {"id": 10**55, "result": [{"x": -0.0, "q": '"\\', "проба": 1.34e-22},
                                      [False, True, None, "🚀\n"], [], {}]}
    data = json.dumps(value, ensure_ascii=False).encode()
    assert same("rpc_json", data, 500) == value
    for impl in (core, reference):
        with pytest.raises(RecursionError):
            impl.rpc_json(b'{"a":[1]}', 1)
    for room in (0, 7, 37, 1400):
        assert same("json_head", value, room) == json.dumps(value)[:room]
    assert mcp_client._rpc_json(b'{"name":"\\ud800"}') == {"name": "\ud800"}
    for invalid in (b"{", b'{"a":1,}', b"[0 1]", b"true false", b"1e", b"+4", b'"\x01"'):
        with pytest.raises(ValueError):
            mcp_client._rpc_json(invalid)


def test_rpc_deep_objects_need_no_python_recursion_and_are_bounded():
    data = b'{"k":[' * 5000 + b'null' + b']}' * 5000
    result = core.rpc_json(data, 10000)
    assert core.json_head(result, 77) == ('{"k": [' * 11)
    with pytest.raises(RecursionError):
        core.rpc_json(data, 9999)


def test_speech_segments_edits_and_subtitle_timing():
    body = {"segments": [
        None, {"text": " "}, {"start": False, "end": 42, "speaker": "SPEAKER_42", "text": "  A "},
        {"text": "ещё слово", "start": -1, "end": 3.005, "speaker": "SPEAKER_42"},
        {"text": "[пауза]", "start": 90000, "end": 0}, {"text": "B", "speaker": 1}]}
    rows = same("speech_segments", body)
    same("speech_segments", {"segments": 3, "text": " \u2001пример "})
    turns, raw = same("speech_turns", rows)
    same("labeled_turns", rows)
    assert len(turns) == 3 and raw[1]["turn"] == 0
    data = [dict(zip(("start", "end", "speaker", "text"), s)) for s in turns]
    edits = {"speakers": {"2": "s"}, "texts": {"0": "другое"}, "names": {"s": "Лена"}}
    shown = same("edited_segments", data, edits, "[", "]")
    assert shown[1]["system"] and shown[2]["original_label"] is None
    for s in ("нет меток", "до\n[SPEAKER_09]: да\nещё\r\nSPEAKER_2: нет\nSPEAKER_09: ",
              "ГОВОРЯЩИЙ 2: Пример\u2028Speaker ３: A\nSPEAKER_01: B"):
        same("labeled_segments", s)
    same("srt_segments", "1\r\n00:00:01,001 --> 00:01:07,100\r\n[SPEAKER_09]: A\r\nB\r\n\r\n"
                         "0:01:07.100 --> 0:02:09.100\nпродолжение\n\nне время\n\n"
                         "0:02:09.100 --> 0:02:10.000\nSpeaker 1: 次")
    for edited in (False, True):
        for width in (1, 5, 84):
            same("transcript_srt", [(0., 22., " A\nB", "раз. два " * 20, edited, False),
                                    (4., 4., "", "[пауза]", False, True),
                                    (10., 45., "", "👋" * 200 + "\tпример", False, False),
                                    (46., 46., "", "[пауза]", False, True)], raw, 7, width)
    same("dub_cues", [*data, {"start": 1.0005, "end": 3.5, "text": "дом --> сад"}], 2.45, 80)
    for volume in (0, 450, -451, -32768):
        same("voiced_pcm", array("h", [0] * 16 + [volume, 777]).tobytes())


def test_tts_limits_and_language():
    rng = random.Random(901)
    for _ in range(160):
        text = "".join(rng.choices(["текст", "…", "!", ", ", ":  ", "?\n", "☃", "🚀", "AB", "\n\n  ", "\u001e", "\t"], k=36))
        limit = rng.randint(1, 34)
        same("speech_phrases", text, limit)
        same("speech_parts", text, limit)
        same("speech_language", text)


def test_document_cues_reflow_and_statistics():
    import html
    import textwrap

    for source, vtt in [
        ("WEBVTT\n\n00:00.001 --> 00:00.550 align:left\n<b>1 &amp; 2</b>\n\n"
         "00:00.800 --> 00:02.500\n1 &amp; 2\n   \nДва. Слова", True),
        ("1\n00:00:00,500 --> 00:00:00,800\nСлово\n\n2\n00:00:00,950 --> 00:00:04,000\n"
         "три! Это\nдва\nслова\n\n3\n00:00:02.000 --> 00:00:09.000 extra\n<i>речь</i> " + "слово-то " * 24, False),
    ]:
        cues = same("subtitle_cues", source, vtt, html.unescape)
        timed = [(same("millis", a), same("millis", b), text) for a, b, _, text in cues]
        srt = same("render_srt", timed)
        same("readability", srt, html.unescape)
        for width in (8, 24, 80):
            for reflow in (True, False):
                same("reflow_subtitles", source, width, vtt, reflow, html.unescape, textwrap.wrap)
    for bad in ("невремя", "00:01.100 --> 00:00.200\nA", "00:00.000 --> 00:02.000"):
        for impl in (reference, core):
            with pytest.raises(ValueError):
                impl.subtitle_cues(bad, False, html.unescape)


def test_markup_sheet_grid_csv_and_word_parts():
    cases = [
        "<table><caption>А &amp; Б</caption><tr><th rowspan='2'>X</th><td>12.5</td></tr>"
        "<tr><td colspan=3>H<sub>2</sub>O</td></tr></table>",
        "# Текст ##\n2) a\n3) b\n  - c\n4) d\n1. X\n### конец\n\n"
        "| Имя | Другой |\n|:---:|---|\n| 001 | A\\|B <br> C |\n| 🌍 | * |",
        "<H2>Hi</h2><br>площадь m<sup>2</sup>, x<sup>abcd</sup> и List<int>.\n"
        "  • **жирный** \t __текст__ \x60код\x60\n<td> 1 </td><td> 2 </td></tr>",
        "<table><tr><td>A</td></tr></table><table><tr><td>B</td></tr></table>",
        "до<table>после <table " * 12, "A\x01 & < > \tB", "",
    ]
    for text in cases:
        same("md_plain", text)
        same("loose_table", text)
        for mode in (False, True):
            same("document_blocks", text, mode)
            same("word_text", "Тест <&>", text, mode, mode)
    same("word_pages", "Скан", [("лист", text, i % 2 == 0) for i, text in enumerate(cases)])
    same("word_pairs", "Пары", ("A", "B"), list(zip(cases, cases[::-1])), True, (False, True))
    same("word_transcript", "Речь", [("А", "б\nв"), ("Г", "<&>")])
    rng = random.Random(13)
    for _ in range(45):
        rows = [[(rng.choice(['"1,2"', "1.230", "007", "0.0001234567890123456", "<", "\n", ""]), rng.randint(1, 4),
                  rng.randint(1, 4), i == 0) for _ in range(rng.randint(0, 16))] for i in range(8)]
        grid = same("table_grid", rows)
        same("grid_texts", grid)
        same("grid_csv", grid)
        same("worksheet", grid)
    same("table_grid", [[("a", 16_385, 1, False), ("b", 1, 1, False)]])
    same("grid_csv", [[None], [], [("cell", ("", 1, 1, False))]])
    grid = same("table_grid", [[("a", 1, 2_000_000, False)], [("b", 1, 1, False)]])
    assert 'ref="A1:A2"' in same("worksheet", grid)
    nested = "<table><tr><td>A<table><tr><td>B</td></tr></table>C</td></tr></table>"
    plain = same("md_plain", nested)
    assert "C" in plain and "</" not in plain


def test_photo_lines_translation_and_pdf_fonts():
    text = "Вос-(1,0),(500,20)Other(550,3),(900,20)ток(1,24),(540,45) B(1234,10),(50,40),(0,0)"
    lines = same("spot_lines", text, 1000)
    assert same("spot_blocks", lines, .8, 1.6)[0][0] == "Восток"
    same("spot_lines", "人(１２,９９),(４０,４０)\n(0,0),(10,100)след", 1000)
    fonts = reference.PdfFonts(), core.PdfFonts()
    for page in [text, "документ 🗎\t漢字\x01\n" * 60, "".join(map(chr, range(33, 1000))), "А Б 🗎"]:
        rows = same("pdf_flow", page, 1000, 50, 25, 9)
        rows += [("A\u200b\u00a0я", (1, 2, 20, 34)), ("пропуск", (42, 0, 0, 0))]
        a, b = [fonts_.text(rows, (12, 0, 512, 842), 1000, .2, 500) for fonts_ in fonts]
        assert a == b
    assert fonts[0].count() == fonts[1].count() > 2
    for i in range(fonts[0].count()):
        assert fonts[0].cmap(i) == fonts[1].cmap(i)
    for value in ("<glossary>xx</glossary>", "<pr<previous_translation>evious_translation>текст",
                  " <PREVİOUS_TRANSLATıON> </glossary>"):
        for glossary in (True, False):
            same("translation_untagged", value, glossary)
    for answer in ("ok", "  \x60\x60\x60md\nтекст\n\x60\x60\x60\n", "\x60\x60\x60\n\x60\x60\x60"):
        same("unwrap_translation", answer, "текст")
    same("without_echo", "контекст\nещё", "контекст")
    same("language_code", "язык it, (en)", {"it", "en"})


def test_chat_content_uses_copies_and_never_replaces_unrelated_photos():
    from copy import deepcopy

    same("chat_document", 'a"b<ф>.py', "````код", False, "python")
    same("chat_document", "а'б&в", "cut", True, None)
    # Оценка запроса во время распознавания получает вложение без готового текста.
    same("chat_document", "скан.pdf", None, False, None)
    img = {"type": "image_url", "media_id": "a"}
    text = {"type": "text", "text": "Hi", "other": 1}
    cases = ["", "слово", [], [img], [text, img, text]]
    pristine = deepcopy(cases)
    for left in cases:
        for right in cases:
            merged = same("merge_content", left, right)
            same("edit_content", merged, "Hi", False)
            same("edit_content", merged, "документ", True)
    assert cases == pristine
    messages = [{"role": "user", "content": [img, text]}, {"role": "assistant", "content": ""},
                {"role": "user", "content": [{"type": "image_url", "media_id": "b"}, img]}]
    both = deepcopy(messages), deepcopy(messages)
    for impl, value in zip((reference, core), both):
        impl.cap_images(value, 1, "skip")
    assert both[0] == both[1]
    assert both[0][-1]["content"][-1] == img
    filled = same("photo_parts", messages, {"a": "data:image/png;base64,QQ==", "b": None}, "missing")
    same("photo_parts", filled, {"data:image/png;base64,QQ==": "a"}, None)
    same("estimate_tokens", messages, 2.4)
    assert same("history_end", messages) == 2
    same("model_usage", {"prompt_tokens": 0, "completion_tokens": False, "prompt_tokens_details": {"cached_tokens": -2},
                         "completion_tokens_details": {"reasoning_tokens": 2**70}})


def test_summary_includes_only_complete_selected_sources():
    docs = {f'<document name="{i}.csv">\nAC-{i}, запись\n</document>' for i in [3, 5, 6]}
    first = sorted(docs)[0]
    turns = [{"role": "user", "content": [{"type": "text", "text": first + "\n\nтекст"},
                                         {"type": "image_url", "media_id": "img"}]},
             {"role": "assistant", "content": "AC-3, запись"},
             {"role": "user", "content": "AC-5. Другой AC-61"},
             {"role": "assistant", "content": "**AC-5**\nитог"}]
    seed = same("retain", "итог", "", turns, 2048, docs, "Первая строка. Дальше\nНет")
    assert first in seed and "AC-5" in seed
    for limit in (8, 320, 560, 2048):
        same("retain", "x" * 300, seed, [], limit, docs - {first}, "🚀" * 90)
    for layout in ((None, None, 0), (12, 4, 5000), (1000, None, 0), (1000, None, 2)):
        for limit in (1024, 8192, 128000):
            same("summary_plan", turns, limit, 2.5, layout, 345, (4096, 2048, 400, 91, 4, 1.5))


def test_file_labels_wrappers_and_commonmark_delivery():
    import chat_artifacts

    requested = "report.md, INDEX.html, plan.tsv, Ряд.txt и t.py."
    for name in ("plan.tsv", ".file.txt", "a.pdf", "Ряд.txt", "t.py", "path/t.py", "x.txt\n", "a.exe"):
        same("safe_name", name)
        for text in (requested, "./" + name, name + ".old", name + ".", "\\" + name):
            same("requested_name", name, text)
    for info in ("file name='plan.tsv' mode=raw", "markdown — report.md", "txt:Ряд.txt", "py:t.py",
                 "file name=x name=y", "studio:file filename=\"t.py\""):
        same("alternate_fence", info, requested)
    fence = "\x60" * 3
    for answer in ("<file name='plan.tsv'>\r\nСтрока\r\n</file>", "<file name='../plan.tsv'>\na\n</file>",
                   "<t.py>\nA\n</t.py>\n<t.py>\nB\n</t.py>", "<t.py>\nA", "<html>hi</html>",
                   f"{fence}py:t.py\n1\n{fence}\n{fence}md\nreport.md\n2\n{fence}",
                   f"{fence}html\n<html>1</html>\n{fence}\n{fence}html\n<html>2</html>\n{fence}",
                   f"**plan.tsv**\n{fence}tsv\nX\n{fence}", f"{fence}txt\nошибка"):
        same("wrapped_files", answer, requested, 4, 120)
        same("answer_files", answer, requested, 4, 120, chat_artifacts.PARSER)


def test_open_webui_branch_suggestions_and_socket_events():
    def compare(name, *args):
        assert getattr(core.owui, name)(*args) == getattr(reference.owui, name)(*args)

    suggestions = [None, {"content": " "}, {"content": " Hi ", "title": [None, "text"]}]
    meta = {"capabilities": {"vision": 0, "file_upload": False}, "i18n": {"ru": {"suggestion_prompts": suggestions}}}
    compare("prompt_suggestions", [], "ru-RU", meta["i18n"])
    for item in ({"id": "m", "info": {"meta": meta}}, {"id": "agent:hidden"}, {"id": "x", "meta": meta}):
        compare("model_item", item, "ru-RU")
    compare("folder_item", {"id": "f", "name": 1})
    args = {"questions": [{"id": "q", "question": "?", "allow_other": None, "options": [
        {"label": "🗂" * 250, "description": "abc" * 800}, None, *[{"label": str(i)} for i in range(25)]]}],
        "allow_other": False}
    outputs = [
        {"type": "function_call_output", "call_id": "x", "status": "failed",
         "output": [{"text": "a"}, {"type": "input_image", "image_url": "/api/v1/files/id/content?v=1"}]},
        {"type": "function_call", "name": "lookup", "call_id": "x", "status": "pending"},
        {"type": "reasoning", "duration": 3.9, "summary": [{"text": "why?"}]},
        {"type": "reasoning", "started_at": 1, "ended_at": 3},
        {"type": "message", "content": [{"text": "A"}, {"text": "B"}]},
        {"type": "future" * 20}, {"type": "future" * 20}, {},
        {"type": "function_call", "status": "requires_approval", "name": "ask_user", "id": "ask", "arguments": args},
    ]
    doc = {"id": "doc", "name": "test"}
    messages = {"a": {"parentId": "b", "output": outputs, "done": False, "error": {"message": "failed"}},
                "b": {"parentId": "a", "files": [doc, None], "timestamp": 2**65}}
    data = {"id": "c", "chat": {"history": {"messages": messages, "currentId": "a"},
                                "files": [doc, {"id": "doc", "name": "other"}, {"id": "unused"}]}}
    compare("chat_item", data)
    compare("chat_files", data, "a")
    compare("call_questions", data, "a", "ask")
    for value in (args, json.dumps(args), "{", None):
        outputs[-1]["arguments"] = value
        compare("branch", data)
    outputs[-1].update(name="other", arguments={"path": "данные"})
    compare("branch", data)
    for kind in ("chat:active", "chat:list", "chat:title", "response:completion", "chat:message:error", "chat:completion"):
        for datum in (None, "A", {}, {"active": True, "pending_approval": True}, {"done": True},
                      {"type": "response.reasoning_text.delta", "delta": "A"}, {"output": outputs},
                      {"type": "response.output_item.added", "item": outputs[-1]}, {"error": {"content": "ошибка"}}):
            compare("normalize", {"chat_id": "c", "message_id": "a", "data": {"type": kind, "data": datum}})
    for impl in (core.owui, reference.owui):
        with pytest.raises(impl.Shape, match="^current message$"):
            impl.branch({"id": "c", "chat": {"history": {"messages": messages}}})


def test_fixed_audio_plans_and_dubbing_validation():
    for op in ("original_voice", "vot_voice", "video_check", "probe", "last_frame", "concat", "concat_video",
               "cut", "compress", "wav", "speech-pcm", "speech-mp3", "join"):
        files = ["a'b.mp3", "2"] if op in ("concat", "concat_video", "join") else ["source"]
        timing = (0.0085, 23.1256) if op in ("wav", "cut") else (None, None)
        same("audio_plan", "ffmpeg", op, files, "dest", timing, ("1.5", "pcm_s16le"), "manifest.txt")
    options = dict(duration=1234, cues=[[0, 1000, 1], [800, 2001, 1.25]], mix="replace", volume=.25)
    for mix in ("mix", "add", "replace"):
        same("voiceover", "ffmpeg", ["video", "C:/media/字幕.srt", "1", "2"], "video.mp4", dict(options, mix=mix))
    for override in ({"duration": True}, {"extra": 0}, {"mix": "other"}, {"volume": -1},
                     {"cues": [(0, 1, True), (2, 3, 5)]}, {"cues": [(1, 0, 2), (1, 2, 3)]}):
        for impl in (reference, core):
            with pytest.raises(ValueError):
                impl.validate_dub({**options, **override}, 4)
    for data in (b"out_time_us=1\nout_time_us=2012001\r\n", b"", b"out_time_us=1\nout_time_us=N/A"):
        same("probe_seconds", data)


def test_track_commands_and_playlists():
    for op in ("clip", "mix", "add", "replace", "join", "mux_subs", "burn_subs", "gif", "webm", "wav_16k_mono",
               "probe", "frame_png", "cut"):
        for ranges in ("0-", "0:02.20-4;6.001–10;1:32:10-"):
            files = ["video"] + (["other"] if op in ("join", "mix", "add", "replace", "mux_subs", "burn_subs") else [])
            opts = dict(operation=op, ranges=ranges, accurate=ranges == "0-", track_speed=1.1, original_volume=.7,
                        track_language="rus", start="00-00-01", length="00-10-12")
            same("track_commands", "ffmpeg", files, "run", "out", opts, ".ass")
    for ranges in ("1:65:10-1:66:11", ".1-2", "2-1", "1-1", "1", "1.0001-4", "0-;" * 50 + "1-"):
        for impl in (reference, core):
            with pytest.raises(ValueError):
                impl.cut_ranges(ranges)


def test_download_events_and_ffmpeg_time():
    for line in ('studio:begin 99 32 "Клип 1"', 'studio:begin 12.5 - "Other"',
                 "studio:step h264 aac downloading  20.25%", "studio:step none aac finished 100%",
                 "studio:step none ac downloading N/A", 'studio:done "file"',
                 'studio:done "file"\t"Youtube"\t"id"', 'studio:done "file"\t"yt"\t"bad\\nname"',
                 "Retrying (1/3)", "[download] 100.0% done", "  [##..] 12.5%  x.mov  ·  15", "ignored"):
        same("download_event", line)
    for line in ("studio:begin 20", "studio:step abc def", "studio:done garbage"):
        for impl in (reference, core):
            with pytest.raises(ValueError):
                impl.download_event(line)
    same("track_duration", "Duration: 01:23:10.50", "00-00-04", "00-02-00")
    for us in (0, 11500, 800000, 12345678, 333333333):
        line = f"out_time_us={us}"
        same("track_percent", line, 7.5)
        for n in (1, 39, 40):
            same("merge_percent", (line + "\r\n" + "progress=end\n" * n).encode(), 7.5)


def test_chat_decimal_subtotals_and_corrections():
    header = ["id", "amount", "group", "state"]
    rng = random.Random(127)
    values = ["-0.00", "+.001", "-.90", "0", "1.999999999999", "123456789012345678901234.567890123456"]
    rows = [[str(i), rng.choice(values), rng.choice(["1", "2", "3"]), rng.choice(["added", "removed"])]
            for i in range(500)]
    for groups in ([], ["group"], ["group", "state"]):
        same("subtotals", rows, header, "amount", groups, {"state": "added"}, {"state": "removed"})
    for wrong in ("1.", "-", ".", "1.02.3", "1e10", "0.1234567890123", "９"):
        for impl in (reference, core):
            with pytest.raises(ValueError, match="точно сложить"):
                impl.subtotals([["0", wrong, "a", ""]], header, "amount", [], {}, None)
    records = [dict(zip(header, row)) for row in rows]
    patches = [{"id": "1", "amount": ".993"}, {"id": "2", "state": "added"}]
    for updates in (patches, [*patches, *patches], [{"id": "missing"}]):
        same("audit_rows", records, updates, "id", "amount", "group", {"state": "added"})


def test_decimal_statistics_and_filtered_sheet_page():
    values = [None, "", "  ", "0", "1 000,5", "1e-201", "-1.0", "1.50"]
    for column in (values, values[:-1], ["2025-01-02", "", "31.12.2024"], ["слово", "2"], []):
        same("column_stats", column, table_analysis.number)
    rows = [[k, v, " "] for k in ("", "b", "a") for v in [*values, "ошибка", "x" * 150]]
    for op in ("sum", "count", "min", "max", "mean", "median"):
        same("report_groups", rows, [0], [1, 2], op, table_analysis.number)
        for column in (values, values[:-1], []):
            same("aggregate", column, op, table_analysis.number)
    sheet = [(i, ["ДА", "✓", "х", str(i % 5)] if i % 2 else ["x"]) for i in range(123)]
    for page in (1, 2, 4):
        for bounds, col in ((None, None), ((0, 3), None), ((1, 4), 3)):
            same("sheet_page", sheet, list(range(0, 123, 2)), page, bounds, col)
            same("sheet_page", sheet, range(123), page, bounds, col)


def test_ocr_and_knowledge_record_context():
    for text in ("<h1>МИНИСТЕРСТВО ОБРАЗОВАНИЯ РОССИЙСКОЙ ФЕДЕРАЦИИ</h1>",
                 "## ПРИКАЗ ОБЩЕГО\nСОБРАНИЯ КОЛЛЕКТИВА", "~~~json\n{}\n~~~",
                 "\x60\x60\x60Markdown\n![фото](src.png) &amp; X\n\x60\x60\x60", "<p>例&nbsp;строка 5</p>", ""):
        for layout in (True, False):
            same("unwrap_ocr", text, layout)
        same("visible_chars", text)
        same("extends_ocr", text, text + "\n" + "слово " * 80)
        same("ocr_warning", text)
        if heading := same("ocr_heading", text):
            same("repair_heading", text, heading, "# " + text.replace("ОБРАЗОВАНИЯ", "ОБРАЗОВАНИХ"))
    same("reconcile_ocr", {1: "тeкст", 2: "текст", 3: "<b>текст</b>"}, [1, 2])
    sample = "Встреча №1\nУчастники: Сидоров И.И., Иванов А.; Пётр; Пётр\nПроект: Тест\nИсполнитель: Иванов А. Б."
    same("record_fields", sample)
    same("record_context", sample.splitlines(), "сидоров")
    same("namesakes", sample, "иванов")
    visible, hidden = same("mask_columns", "A [1] Имя\tPassword\r\nB [1] Имя\tОткрыто\n"
                           "A [2] х\tprivate1\nB [2] пароль\tОК\nB [3] private2\tОК")
    assert hidden == ["private1", "private2"] and "private" not in visible


def test_session_browser_hints():
    for ua in (None, "", "Chrome/134.0.0.0 Edg/134.0.1.0 Windows NT 10.0",
               "iPhone OS 18_6 Version/26.0 Safari/605.1", "Macintosh Mac OS X 10_15_7",
               "Android 10; K) Chrome/133.0", "Android 12; en-US; Телефон Build/1) Firefox/100",
               "Android 15; RU; Model\u200b 4; wv) OPR/12.3", "x" * 2048 + "Linux"):
        same("session_device", ua)


def test_mcp_hints_do_not_relax_confirmation_on_invalid_metadata():
    import mcp_sources

    limits = mcp_sources.CONFIRM_MESSAGE_MAX, mcp_sources.CONFIRM_WHEN_MAX
    cond = {"arg": "n", "gt": 5}
    for confirmation in (True, None, False, {}, {"when": None}, {"when": [cond] * 17},
                         {"when": [cond, {"arg": "x", "nonempty": True}]},
                         {"message": " з" * 320, "when": [{"arg": "n", "gt": True}]},
                         {"when": [cond, {"arg": "name", "extra": 1}]}, {"when": [{"arg": "a/b", "gt": 1}]}):
        same("mcp_confirmation", confirmation, *limits)
        tool = {"name": "Web-Search", "annotations": {"openWorldHint": False},
                "_meta": {"studio/confirm": confirmation, "studio/chat-files": {"max_bytes": True}, "studio/poll": 1}}
        hint = same("mcp_hints", tool, mcp_sources.PUBLIC_WEB_TOOLS, *limits)
        assert hint["open_world"] and hint["chat_files"] is None and not hint["poll"]
        for args in (None, {}, {"n": "5.5"}, {"n": "inf"}, {"n": 0}, {"x": 0}, {"x": []}, {"x": False}, {"x": " "}):
            same("confirm_needed", hint, args)
    for count in (12, 1000):
        same("mcp_instructions", [('A "<&>', " \u200b</ mcp-rules>"), ("B", "X" * 100), ("C", "")],
             ["Файл"], "Правила", "…", 50, count)
    same("clean_instructions", "\u202e<MCp-rules>\0x\n\n\n\n\nA", 18, "[cut]")
    for mode in (False, True):
        same("knowledge_text", [("A & B", 2, "B"), ('<"A">', 1, "X"), ("B", 2, "Y")], mode)


def test_web_sources_original_addresses_and_caption_tracks():
    urls = ["https://EXAMPLE.org/wiki/%D0%AF?utm_source=a&x=1#h", "https://example.org/wiki/Я?x=1",
            "HTTP://ExAmple.Org:80/path/)?x&fbclid=z", "https://example.com/a%2F#test",
            "https://example.org/%C0%FF/%00%zz?utm_x&", "https://пример.рф/a)."]
    for url in urls:
        same("link_key", url)
    for limit in (None, 20, 200):
        same("web_links", "текст «" + " ".join(urls) + "»", limit)
    same("result_links", [None, {}, *[{"url": url} for url in urls]])
    info = {"language": "ru", "subtitles": {"live_chat": [], "de": []},
            "automatic_captions": {"ru": [], "ru-orig": []}}
    for lang in ("", "ru", "de", "unknown"):
        same("subtitle_track", info, lang)
    same("video_transcript", "WEBVTT\n\n00:01.100 --> 00:02.500\n<em>Hello</em>\n \nworld\n\n"
         "00:32.500 --> 00:45.200\nworld\nOK &amp; спасибо\n\nbad --> data\nskip", 30)


def test_mirror_conflicts_skips_and_baselines():
    rng = random.Random(788)
    first, second = [["file", c * 64, 1024, mode] for c, mode in (("1", 1), ("2", 0))]
    entries = [first, second, ["dir", "", 0, 0], ["skip", "", 0, 0], ["link", "../dir", 0, 0],
               ["link", "d/b", 0, 0], ["link", "/absolute", 0, 1]]
    paths = ["X", "x", "d", "d/a", "d/b", "dir", "dir/b", "d/b/c", "Straße", "документ"]
    for _ in range(75):
        source, target, previous = [{k: rng.choice(entries) for k in paths if rng.random() > .2} for _ in range(3)]
        source["run"] = [*first[:3], None]
        target["run"] = second
        held = {k: {tuple(first), tuple(second)} for k in ("d/a", "x", "run")}
        updates, remove, changes, _, _ = same("mirror_plan", source, target, previous, True, held, {"x"})
        same("next_baseline", source, target, previous, updates, remove)
        pending = {c[0] for c in changes} - set(updates) - set(remove)
        same("source_state", source, previous, pending)
        keep = [i for i, c in enumerate(changes) if len(c) >= 5 and c[4]][:1]
        args = changes, keep, True, updates, remove
        try:
            expected = reference.mirror_selection(*args)
        except ValueError as exc:
            with pytest.raises(ValueError, match=str(exc)):
                core.mirror_selection(*args)
        else:
            assert core.mirror_selection(*args) == expected
        kept = same("grown_versions", {"gone": [second], "d": [first]}, previous, target, 2)
        same("held_versions", kept, [previous, target])
    files = {str(i): ["file", "0" * 64, 0 if i < 145 else i, 0] for i in range(150)}
    assert list(core.MirrorBatches(files, 50)) == list(reference.MirrorBatches(files, 50))
    huge = core.MirrorBatches({"file": ["file", "1" * 64, 2**63 - 1, 0]}, 4194304)
    assert next(huge) == [["file", 0, 4194304]]
    assert next(huge) == [["file", 4194304, 4194304]]


def test_media_library_quota_selection_and_stable_folder_order():
    entries = {str(i): {"path": path, "created": i, "size": size} for i, (path, size) in enumerate([
        ("d", None), ("d/b", 0), ("d/а", None), ("d/а/файл", 4), ("d/a", 3), ("other", 2), ("dd", None)])}
    entries["3"]["modified"] = 20.25
    for limit in (4, 100):
        same("library_usage", entries, limit)
        for prefix in ("", "d/", "d/а/"):
            same("library_children", entries, prefix, limit)
    for ids in (["1", "5", "0"], ["0", "2"], ["5", "0", "3"]):
        expected = same("library_sources", entries, ids)
        assert list(core.library_sources(entries, ids)) == list(expected)
    for ids in (["0", "5"], ["1", "2"], ["4"]):
        same("library_selected", entries, ids)
    for ids in (["0", "1"], ["1", "1"], []):
        for impl in (core, reference):
            with pytest.raises(ValueError):
                impl.library_selected(entries, ids)


def test_mcp_catalog_layout_limits_and_multipart_messages():
    choices = ["one", " ", "two", "auto", "\x00", "default", "x" * 130, 1, None]
    same("model_catalog", {"data": [{"id": name} for name in choices]}, 128, 256)
    for name in choices:
        same("valid_model_id", name, 128)
    same("service_models", {"services": {"llm": {"model": "one"}, "ocr": {"model": "other"}},
                            "declarations": {"llm": {"object": "limits", "services": [
                                {"gateway_path": "/chat", "names": ["one", "two"], "complete": True},
                                {"gateway_path": "/other", "names": ["three"]}]}}}, ("/chat",))
    parts = [{"properties": {"type": {"const": "text"}, "text": {"type": "string", "maxLength": 3}}},
             {"properties": {"type": {"const": "image_url"}}}]
    content = {"anyOf": [{"type": "string", "maxLength": 5},
                         {"type": "array", "maxItems": 4, "items": {"oneOf": parts}}]}
    properties = {"messages": {"maxItems": 8, "items": {"properties": {"content": content}}},
                  "reasoning_effort": {"type": "string", "enum": ["none", "high"]},
                  "tools": {"type": "array"}, "top_k": {"type": "integer"}, "model": {"enum": choices}}
    tool = {"schema": {"properties": properties}}
    same("declared_models", tool, 128, 256)
    same("chat_sampling", tool, ["top_k", "reasoning_effort", "temperature"])
    same("chat_message_limit", tool, 100)
    same("chat_controls", tool)
    same("chat_attachments", tool)
    properties["thinking"] = {"type": "boolean", "enum": [False, True]}
    same("thinking_field", properties)
    messages = [{"role": "assistant", "content": "not split"}, {"role": "user", "content": "ab😀cdef"},
                {"role": "user", "content": [{"type": "text", "text": "ab😀cdef", "flag": True},
                                             {"type": "image_url", "media_id": "id"}]}]
    for n in (4, 3, 0, None, False, "3"):
        content["anyOf"][1]["maxItems"] = n
        layout = same("chat_text_layout", tool, 100)
        same("fit_chat_text", messages, layout)
    assert messages[1]["content"] == "ab😀cdef"
    for prop in (None, {}, {"minimum": 2.5, "maximum": 10}, {"minimum": True}, {"enum": [1, False]},
                 {"minimum": 2, "maximum": 1}, {"enum": ["x" * 81]}, {"enum": [1, "x"]}):
        same("field_limits", prop, 10**6, 64, 80)


def test_catalogue_keeps_only_listed_aliases_and_prioritizes_explicit_capabilities():
    from copy import deepcopy
    import capabilities
    import chat_sampling
    import connections

    fields, rules = connections.CONTEXT_FIELDS, capabilities.NAME_RULES
    data = [{"id": "m", "context_length": True, "model_info": {"max_model_len": 32000}},
            {"id": "alias", "architecture": {"output_modalities": ["image"]}},
            {"id": "org/GPT-4o-test", "parameters": {"top_k": {"supported": True, "default": 30}}},
            {"id": "excluded", "architecture": {"input_modalities": []}}, None, {}]
    for item in data:
        if isinstance(item, dict):
            same("metadata_capabilities", item)
            same("context_size", item, fields)
        same("model_entry", item, 200, fields, rules)
    for model in ("org/GPT-4o-test", "model-tts", "org/abc-transcribe-test", "unknown"):
        same("named_capabilities", model, rules)
    models = same("model_items", data, fields, chat_sampling.catalogue)
    services = [{"service": "vllm", "available": True, "client_alias": "alias", "gateway_fast_alias": "unlisted",
                 "models": ["alias", "m", "unlisted"], "model_parameters": {"m": {"top_p": {"default": 0.9}}}}]
    for window in (None, 65536):
        services[0]["limits"] = {"context_window": window}
        a, b = [impl.resolve_aliases(deepcopy(models), services, chat_sampling.catalogue) for impl in (core, reference)]
        assert a == b and a[1]["context_length"] == (window or 32000)
        assert not any(m["id"] == "unlisted" for m in a)
    options = {"photo": {"named": {"api_id": "m", "capabilities": ["vision", "edit"]}, "missing": {}}}
    same("discovered_models", options["photo"], ["m", "named", "other"])
    entries = same("configured_models", options, [{"id": "m", "caps": [{"name": "vision", "source": "name"}]}],
                   ["m", "other"], 4)
    assert [entry["id"] for entry in entries] == ["named", "missing", "other"]
    listed = [{"id": "m", "caps": [], "context_length": 8192}]
    shared = {"photo": {"one": {"api_id": "m"}, "two": {"api_id": "m"}}}
    aliases = same("configured_models", shared, listed, None, 4)
    assert aliases == [dict(listed[0], id=name) for name in ("one", "two")]
    both = same("configured_models", {**shared, "chat": {"m": {}}}, listed, ["m"], 4)
    assert {model["id"] for model in both} == {"m", "one", "two"}
    operation = {"photo": {"describe": {"api_id": "m", "format": "description", "capabilities": ["describe"]}}}
    chat, description = same("configured_models", operation, listed, None, 4)
    assert chat == listed[0] and description["id"] == "describe" and description["caps"]
    probes = {"named": {"ok": True}, "other": {"ok": False}, "new": {"ok": True, "source": "browser"}}
    assert core.with_probes(deepcopy(entries), probes) == reference.with_probes(deepcopy(entries), probes)


def test_strict_csv_json_rows_and_dialect_detection():
    import csv

    rng = random.Random(551)
    atoms = ["a", "Ё", "🚀", '"', '""', '"item"', "\t", "\r", "\n", ",", ";", "|", " ", "\0"]
    for _ in range(600):
        text = "".join(rng.choices(atoms, k=rng.randint(0, 60)))
        delimiter = rng.choice(["", "", ",", ";", "\t", "|"])
        args = text, delimiter, csv.field_size_limit()
        try:
            expected = reference.text_rows(*args)
        except (ValueError, csv.Error) as e:
            with pytest.raises(type(e)) as failure:
                core.text_rows(*args)
            assert str(failure.value) == str(e)
        else:
            assert core.text_rows(*args) == expected
    same("text_rows", 'A;B\r\n"текст;\r\nещё";"Hi ""a"""\r\n', "", csv.field_size_limit())
    same("text_rows", "Итог;Доля\n\n1;0.2\n", ";", csv.field_size_limit())
    with pytest.raises(csv.Error):
        core.text_rows("A;длинное", ";", 3)
    with pytest.raises(csv.Error):
        reference.text_rows("A;длинное", ";", 3)
    same("object_rows", [{"a": "x", "b": False}, {"b": 0, "c": None}], 9)
    for data in ([{}], [{"a": []}], [{"a": float("inf")}], [{"a": 1, "b": 2}, {"c": 1}]):
        for impl in (reference, core):
            with pytest.raises(ValueError):
                impl.object_rows(data, 4)


def test_mcp_version_status_reply_and_download_contracts():
    limits = 1024, 2, 20, 30
    files = [{"key": "report", "title": " A\nB ", "max_bytes": 2048},
             {"key": "report", "title": "copy", "max_bytes": 10},
             {"key": "dir/file", "max_bytes": 1}, {"key": "item", "max_bytes": True},
             {"key": "valid-2", "max_bytes": 12}, {"key": "valid-3", "max_bytes": 13}]
    for version in (1, 2, True, None):
        data = {"experimental": {"studio/user-files": {"version": version, "files": files},
                                 "studio/files": {"version": version, "max_upload": 50, "chunk": 3},
                                 "studio/jobs": {"version": version}}}
        same("mcp_features", data, limits)
    same("mcp_features", None, limits)
    for size in (1, True, -1, 3.2, 10**30):
        same("mcp_file_item", files[0], {"present": 1, "size": size, "mtime": size})
        same("mcp_state", {"state": "ok", "queue": size, "queues": {"models": size},
                           "message": "ABC\nD" * 30}, ("ok", "busy", "down"), 10**6, 40)
    key = "job_" + "1" * 32
    same("mcp_jobs", {"jobs": [{"id": key, "status": "new", "created_at": 1.25}, {"id": "bad"}],
                      "next_cursor": key}, {"queued", "running"})
    aid = "art_" + "a" * 32
    valid = {"id": aid, "mime_type": "audio/mpeg", "name": "a.mp3", "download_path": f"/artifacts/{aid}/content"}
    assert len(same("mcp_artifacts", {"artifacts": [dict(valid, download_path="/"), valid, *[None] * 126, valid]})) == 1
    same("mcp_first_text", {"content": [{"text": v, "type": "text"} for v in ("😀", "\ud800", "длинный")]}, 6)
    for data in ({"segments": [{"speaker": "S", "text": "Hi"}, {}, {"text": "!"}]},
                 {"choices": [{"message": {"content": "ответ", "tool_calls": []}, "finish_reason": "stop"}]},
                 {"markdown": "A"}, {"choices": [3], "usage": []}):
        same("mcp_result_text", data, 3)
        same("mcp_chat_reply", data, {"top_p": .5})


def test_profiles_sampling_and_streaming_provider_choices():
    import profiles

    raw = {"top_k": -1, "temperature": 0.32, "top_p": 1, "thinking_token_budget": 10**30,
           "min_p": 0, "reasoning_effort": "xhigh", "max_images": 4, "max_tokens": 4000}
    for model, host, provider, mode in [
            ("org/GPT-5.2-2025-11-18", "", "openai", "effort"),
            ("gpt-5.2-pro", "", "openrouter", ""), ("gpt-5.2", "", "openrouter", "router"),
            ("deepseek-v4", "", "srvllm", "deepseek_effort"), ("deepseek-chat", "api.deepseek.com", "", "native"),
            ("kimi-k2.5", "api.moonshot.cn", "", "native"), ("qwen-27b", "", "s06", "template")]:
        same("profile_params", raw, provider)
        assert same("thinking_mode", model, host, provider, provider == "s06", False) == mode
        for enabled in (True, False):
            for level in ("low", "", None):
                same("thinking_params", mode, enabled, level)
    same("rejected_param", "Unsupported top_p and temperature", raw, profiles.REJECTED)
    for data in (raw, None, {"temperature": True, "min_p": math.inf, "top_p": 0, "top_k": 2.0},
                 {"reasoning_effort": "unsupported", "top_k": -2, "thinking_token_budget": False}):
        same("reported_params", data)
    same("sampling_catalog", {"temperature": {"default": 0}, "top_k": {"supported": False, "default": 4},
                              "top_p": {"supported": 0}, "thinking_token_budget": {
                                  "supported": True, "default_mode": "automatic", "default": -1},
                              "reasoning_effort": {"supported": True, "default_mode": "template"}})
    chunk = {"choices": [None, {"delta": {"reasoning_content": 1, "reasoning": "думаю", "content": "☀"}},
                         {"delta": 1, "finish_reason": ""}, {"delta": {"tool_calls": [{}]}, "finish_reason": "stop"}]}
    same("stream_choices", same("stream_json", json.dumps(chunk)))


def test_tool_calls_across_interleaved_fragments_and_character_budget():
    for backend in (core, reference):
        calls = backend.ToolCalls()
        assert calls.extend([None, {"index": 63, "function": {"name": "f", "arguments": "я"}},
                             {"index": "invalid", "id": "first"}])
        assert calls.extend([{"index": 63, "id": "second", "function": {"name": "ignore", "arguments": "☀"}},
                             {"id": "ignore", "function": {"arguments": "A"}}])
        assert calls.finish() == [("first", "", "A"), ("second", "f", "я☀")]
        assert calls.extend([{"index": 1, "function": {"arguments": "🧰" * (256 * 1024)}}])
        assert not calls.extend([{"index": 0, "function": {"arguments": "x"}}])
        for bad in [{"index": -1}, {"index": 64}, {"index": 10**50}, {"function": {"name": "x" * 257}}]:
            assert not backend.ToolCalls().extend([bad])


def test_tool_results_preserve_urls_unicode_and_original_steps():
    for body in ('{"name":"пример","arguments":{"q":"ёж"}}', '{"name":"test","arguments":', '{"unknown":1}',
                 '{"name":"t","arguments":null}', '{"name":"x","arguments":"\u2601"}'):
        same("text_calls", f"Ответ\n <tool_call>{body}</tool_call>\n<tool_call>{{}}</tool_call> конец")
    text = "А" * 190 + " https://example.org/a https://example.org/b"
    same("tool_excerpt", text, 64, "…")
    for budget in (-1, 150, 500):
        original = [{"role": "system", "content": "base"}, {"role": "user", "content": [{"type": "image_url"}]},
                    *[{"role": "tool", "content": text} for _ in range(3)]]
        def compact(backend):
            messages = original.copy()
            request = [dict(original[0], content="system notes"), *messages[1:]]
            used = backend.compact_tools(messages, request, 2.15, 20, budget + 1000, 64, "…")
            return used, messages
        assert compact(core) == compact(reference)
        assert original[-1]["content"] == text


def test_workbench_parameters_include_all_overrides_and_keep_secrets_external():
    import media_options as options

    for changes in ({}, {"max_height": 720, "trim_start": "00-00-03.10", "full_playlist": True},
                    {"quality": "subs_en", "translate": True, "cookies": True, "playlist_items": "2-4,9"},
                    {"quality": "audio", "audio_format": "wav", "translate": True, "recorded_only": True},
                    {"playlist_start": 3, "playlist_end": 7, "trim_end": "00-10-00", "recorded_only": True}):
        opts = options.Download(urls=["https://example.org/1"], **changes).model_dump()
        same("download_config", opts, "local", 123456, "output", "cookies", "merge")
    for changes in ({}, {"remote": True, "asr": True, "speakers": 3, "threads": None, "video_codec": None},
                    {"remote": True, "quality": 0, "rotation": 0, "speed": 0.75, "enable_log": True}):
        config = same("edit_config", options.Edit(**changes).model_dump(), "input", "output", "log")
        assert config["remote"]["api_key"] == "${TRANSCODE_API_KEY}"
    for values in ("1-0", "0", "03", "1--2", "1,٢", "1-100001", "+2"):
        for backend in (reference, core):
            with pytest.raises(ValueError, match="playlist"):
                backend.download_ranges(values, None, None, None, None)


def test_bridge_replies_bound_lists_drop_unknown_fields_and_keep_windows_names():
    import computer_info as info

    key = "a" * 24
    row = {"id": "pi", "source": "native", "version": "1.2.3-abc", "latest": "3.1", "installed": 1,
           "installations": [{"installation": key, "used": True}, {"installation": key, "desktop": True}]}
    detail = {"source": "npm", "tool": "codex", "state": "error", "reason": "license", "code": 2**32-1}
    data = {"items": [None, row, row, {"id": "codex", "code": "bad path", "count": -1, "free": True}],
            "update": {"tool": "all", "details": [detail, dict(detail, code=True), {"tool": "other"}],
                       "results": {"pi": "done", "other": "done"}},
            "lines": [1, "old", "\x7f\u0001ok\t\ud800🙂"], "checked_at": float("inf"),
            "projects_roots": ["p\ud800", "p\ud800", "\0"], "memory": {"used": 2**63-1, "available": 3, "total": 2},
            "disks": [{"path": "p\udfff", "total": 3, "free": True}]}
    for visible in (info.SOFTWARE, info.LEGACY_AGENTS):
        same("software", data, visible, info.SOFTWARE, info.AGENT_SOFTWARE, info.SOURCES, info.UPDATE_FAILURES)
    same("self_check", data, info.CHECKS)
    same("log_lines", data, 2, 4)
    same("computer_snapshot", data)
    hit = {"chat": "01234567-abcd-0000-0000-1234567890ab", "project": "a" * 16, "title": "𐀀" * 250,
           "snippets": [{"role": "system"}, {"role": "user", "text": "a\udfff"}, 3]}
    for single in (True, False):
        same("agent_hits", {"items": [hit, dict(hit, chat=hit["chat"].upper()), dict(hit, project="x")]},
             single, {"claude": ()})


def test_pdf_selection_layout_and_scan_attachment_limits():
    assert same("page_indices", "3, 001 – 3,4-4", 5) == [2, 0, 1, 3]
    for raw in ("3-2", "007", "1-3,", "1--2", "+2", "0", "1-２"):
        for backend in (reference, core):
            with pytest.raises(ValueError, match="pages"):
                backend.page_indices(raw, 4)
    same("pdf_tables", [(3, "Шапка\n| A | B | C |\n 12  -1,25  001\n\n1\t2"), (1, " 3.5 |4")],
         99, table_analysis.number)
    for layer in ("CamScanner" * 8, "CamScanner\n" + "слово " * 8, "x" * 40, "x" * 30 + "�" * 10):
        same("has_layer", layer, 40)
    for data in ([], [("", False)], [("", False), ("A", False)], [("", False), ("Б", True)]):
        same("scan_plan", same("scan_pages", data), 50)
    rows = [dict(n=1, state="failed", detail="нет"), dict(n=2, state="blank", detail=None),
            dict(n=3, state="done", detail="☀", text="🔍" * 90)]
    for marks in (True, False):
        for limit in (0, 1, 64, 500):
            assert len(same("scan_attachment", rows, marks, limit, "[…]")) <= limit


def test_scan_projection_keeps_quarter_degree_steps_and_ignores_single_stamp():
    from PIL import Image, ImageDraw

    for size, angle in [((421, 405), 2.75), ((480, 360), -3), ((412, 310), 0.25), ((211, 199), 7.5)]:
        image = Image.new("L", size)
        draw = ImageDraw.Draw(image)
        for y in range(20, size[1]-10, 18):
            for x in range(25, size[0]-20, 12):
                draw.rectangle((x, y, x + 5, y + 8), 255)
        same("scan_glyphs", image.tobytes(), *size)
        rotated = image.rotate(angle)
        same("deskew_angle", rotated.tobytes(), *size)
    with pytest.raises(ValueError):
        core.deskew_angle(b"", 512, 512)


def test_chat_export_escapes_literals_fences_and_source_links_in_both_languages():
    import exports

    tools = [
        {"kind": "search", "query": " <поиск> ", "results": [
            {"title": "[title]", "url": "https://example.org/a", "published": "2026"},
            *[{"title": "разделитель", "url": f"https://example.org/{chr(n)}b"} for n in range(28, 32)],
            {"title": "a", "url": "file://local"}]},
        {"kind": "page", "url": "https://example.org/", "error": "fail"},
        {"kind": "mcp", "server": "A", "tool": "b", "files": [{"name": "[x]", "url": "private"}]},
        {"kind": "youtube", "title": "C#*", "channel": "D", "lang": "en", "url": "https://example.org/v"},
        {"kind": "part", "title": "A!"}, {"kind": "knowledge", "sources": ["[x]", 2]}, {"kind": "other"}]
    snapshot = {"title": " <name> &\n\"' test", "messages": [
        {"role": "user", "text": "first\r\n## heading\r  + abc\n1. A\n３) C\n\n <img>", "skill": "line\n#"},
        {"role": "assistant", "text": "**ответ**", "tools": tools, "status": "streaming", "error": "нет",
         "reasoning": "\x60\x60\x60\x60\x60", "steps": [{"input": {"k": "Я"}, "name": "a<", "text": 1}],
         "attachments": [{"name": "a<b"}, {}], "images": [{"name": "c"}], "files": ["q"]}]}
    for lang in ("ru", "en"):
        parts = same("export_parts", snapshot, lang, exports.ENGLISH, exports.server_word)
        result = same("chat_markdown", parts)
        assert "разделитель" in result and "[разделитель](" not in result
        assert "private" not in result and "\\## heading" in result and "**ответ**" in result


def test_zip_directory_matches_struct_for_large_offsets_sizes_flags_and_attributes():
    for threshold in (1, 0xFFFFFFFF):
        writers = [backend.ZipDirectory(threshold) for backend in (core, reference)]
        assert writers[0].end() == writers[1].end()
        for name, size in [("ascii/", 0), ("имя.txt", 7), ("💾", 2**32-1), ("f", 1), ("large", 2**35)]:
            local, expected = [w.entry(name, (0x1234, 33), 0xFFFFFFFF, size) for w in writers]
            assert local == expected
            assert writers[0].count == writers[1].count
            assert writers[0].end() == writers[1].end()
    names = ["text.txt", "TEXT.TXT", "text-2.txt", "text.txt", ".env", "..", "/", "a\\b", "⊕", "", "nul\x00"]
    same("media_names", [{"download_name": n} for n in names])
    sets = [backend.ArchiveNames() for backend in (core, reference)]
    for name in names * 2:
        clean = same("archive_name", name, "file")
        assert sets[0].chat(clean) == sets[1].chat(clean)


def test_changes_are_checked_against_original_speakers_and_applied_to_the_latest_edits():
    segments = [dict(start=n, end=n+1, speaker=label, text="Оригинал") for n, label in enumerate(["A", "B", None])]
    changes = same("check_edits", segments, {"00": "два\0 \t слова", "2": None}, {"A": "  A ", "B": "А👩‍💻"},
                   {"0": "B", "1": None}, 100, 8)
    def apply(backend):
        edits = {"texts": {"2": "правка"}, "names": {"A": "Имя"}, "speakers": {"1": "A"}}
        result = backend.apply_edits(segments, edits, changes, "[", "]")
        return result, edits
    assert apply(core) == apply(reference)
    for texts, names, speakers in [({"0003": ""}, {}, {}), ({"0": "\x02"}, {}, {}), ({}, {"A": "a\u2028b"}, {}),
                                   ({}, {}, {"2": "A"}), ({"４": "a"}, {}, {})]:
        for backend in (core, reference):
            with pytest.raises(ValueError):
                backend.check_edits(segments, texts, names, speakers, 1, 20)
    text = "Да? Решили.\nПовтор!\r\nПовтор! Поручили до 5 числа. 问题? " + "Ё" * 10000 + "\nТема."
    for kind in ("interview", "meeting"):
        same("minutes_outline", text, kind)


def test_uploaded_and_masked_table_reports_keep_stable_order_totals_and_filtering():
    from knowledge_records import ExcelQuery

    columns, entries = same("table_entries", [[" Команда", "Сумма "], ["Б", "1,5"], ["А", "1.5"], ["Б"],
                                             ["В", "—"], ["Г", "5"]], 50)
    rows = [list(row.values()) for row in entries]
    filters = [{"column": "2", "op": "number_gte", "value": "1,5"}]
    for opts in ({}, {"top": 0, "sort": "Сумма"}, {"sort": "Команда", "order": "asc", "preview": True},
                 {"group": ["Команда"], "metric": "Сумма", "agg": "median", "filters": filters},
                 {"group": "Команда", "order": "asc"}, {"metric": "Сумма", "agg": "mean", "chart": "pie"}):
        for inspect in (False, True):
            same("table_report", columns, rows.copy(), opts, inspect, 99, table_analysis.number)
    text = "Данные [1] Имя\tСумма\nДанные [2] Б\t2\tда\nДанные [3] А\t1\t✔\nДанные [4] А"
    for query in (ExcelQuery(), ExcelQuery(schema_only=True), ExcelQuery(filters=filters),
                  ExcelQuery(assignee_column=1, checks_columns="B:c"), ExcelQuery(page=10**30)):
        same("indexed_sheet", text, query, table_analysis.number)


def test_document_codecs_surrogate_pairs_names_and_markdown_help():
    for text in ("", "Текст\nВторая строка", "пример 𐀀", "ΑΒΓ", "Ёж", "A"*60+"Б"*60):
        for codec in ("utf-16", "utf-16-le", "utf-16-be", "utf-8-sig", "utf-8", "cp1251"):
            same("plain_text", text.encode(codec, "replace"), 0.3)
    same("plain_text", bytes(range(32, 256)), 0.3)
    for data in (b"\xff\xfe\x00", b"\xfe\xff\x00\x00", b"\xff\xfe\x00\xd8", b"A\x00B"):
        for engine in (reference, core):
            with pytest.raises(ValueError):
                engine.plain_text(data, 0.3)
    for raw in ("../../a/b//.", "c:\\папка\\file.txt", "..", "/", "\0имя\t.txt\n", "А" * 100):
        same("document_name", raw, 50)
    for raw, old in [("новое\nимя.M4A", "имя.m4a"), ("a\x00b", "2026.01"), ("текст", ".docx")]:
        same("rename_document", raw, old, 60)
    text = ("вступление\n# Файлы\n## help Первая\n[здесь](#id) и ![плакат](img/abc.png)\n"
            "~~~\n## код\n~~~\n## test Вторая\n[страница](https://example.org/1)\n[a](mailto:me@example.org)")
    same("guide_headings", same("guide_text", text, True))
    same("guide_topics", text)
    same("guide_text", "[" * 10000 + "[конец](../../a)", False)


def test_user_cards_and_public_steps_do_not_include_internal_file_handles():
    step = {"kind": "mcp", "text": "скрыто", "sid": 8, "stamp": "private", "files": [
        {"name": "файл", "path": "hidden", "aid": "secret", "project_media_id": "id", "preview_kind": "text"}, None]}
    assert same("public_step", step) == {"kind": "mcp", "files": [
        {"name": "файл", "mime": "", "has_path": True, "project_media_id": "id", "preview_kind": "text"}]}
    same("public_step", dict(step, kind="part"))
    same("public_step", dict(step, kind="part", part=1))
    same("tool_history", [step], lambda v: v["text"])
    for args in (None, {}, {"question": " ? ", "options": [" да ", " нет "], "allow_text": False},
                 {"question": "?", "allow_text": 1}, {"question": "?", "options": [], "allow_text": False},
                 {"items": [{"text": " дело ", "status": "done"}]}, {"items": ["bad"]}):
        same("question_card", args, 120, 10, 4)
        same("todo_items", args, 10, 8, ("pending", "done"))
    args = {"url": "  строка \t  запроса  "}
    same("web_label", args, "url", True, 13)
    same("web_asked", args, "url", 12)


def test_lookup_iterator_uses_original_line_keys_and_filters_before_shortening():
    from datetime import date
    from knowledge_records import Lookup

    body = ("Участники: Соколов А., Елена\nПроект: Тест\nСовещание около 10.02.2026\r\n"
            "Срок 11.02.2026 — " + "x" * 1050 + " Соколов А.\nВстреча 14.02.2026\nСрок 15.02.2026")
    book = "Лист [1] Имя\tСрок\nЛист [3] Соколов А.\t2026-03-01\nЛист [4] Елена\t2026-03-02"
    for name, text in (("Протокол.txt", body), ("текст.txt", body), ("book.xlsx", book)):
        for mode in ("mentions", "person", "connections", "meetings", "deadlines"):
            for opts in ({"query": "соколов"}, {"query": "нет такого"}, {"who": "Елена"},
                         {"start": date(2026, 2, 12)}, {"end": date(2026, 2, 13), "query": "Соколов", "line_only": True}):
                q = Lookup(mode=mode, **opts)
                assert list(core.lookup_rows(name, text, q, 20)) == list(reference.lookup_rows(name, text, q, 20)), (mode, opts)


def test_bridge_hello_catalogs_keep_known_capabilities_and_strict_types():
    import agent_release
    import bridge

    rules = (bridge.HELLO_FLAGS, bridge.HELLO_CATALOGS, bridge.ENGINE_FEATURES,
             bridge.DEEPSEEK_SKIPPED, agent_release.VERSION)
    catalog = {"version": "1", "models": [{"id": "test", "label": "Пример"}], "efforts": ["high", "high"],
               "features": ["mcp", "fork", "other", "mcp"], "defaults": {"access": None, "unknown": 2}}
    frame = {"t": "hello", "v": 1, "cc_version": "", "projects_root": "work\ud800", "has_pin": True,
             "models": [], "efforts": [], "images": True, "unknown": True, "studio_install": "ready",
             "limits": {"images": 1, "attachments": 4, "unknown": 3}, "platform": "linux",
             "codex": dict(catalog, models=[dict(catalog["models"][0], efforts=["low", "high"])]),
             "opencode": catalog, "pi": catalog, "antigravity": {"efforts": [], "models": []},
             "deepseek": dict(catalog, models=[{"id": '["service","model"]', "label": "Demo"}],
                              settings={"profile": None, "applied": [], "skipped": [{"name": "x", "reason": "unknown"}]})}
    result = same("bridge_hello", frame, *rules)
    assert result["codex"]["efforts"] == ["high", "low"] and "unknown" not in result
    for changes in ({"has_pin": 0}, {"models": [None]}, {"limits": {"images": True, "attachments": 1}},
                    {"efforts": [""]}, {"pi": dict(catalog, efforts=["a b"])}, {"deepseek": catalog},
                    {"codex": dict(catalog, efforts=["fake"])}, {"agent_version": "1.2"}, {"images": []}):
        for backend in (core, reference):
            with pytest.raises(ValueError, match="hello"):
                backend.bridge_hello({**frame, **changes}, *rules)


def test_composed_history_keeps_source_ids_and_suppresses_refused_documents():
    import chat_core

    def msg(i, role, content, status="done", **fields):
        return {"role": role, "id": str(i), "content": content, "status": status, "model": "m",
                "tools": None, "error": None} | fields
    steps = [{"kind": "page", "text": "source"}, {"kind": "knowledge", "auto": True},
             {"kind": "part", "part": 1}, {"note": "n"}]
    rows = [msg(0, "user", "old"), msg(1, "assistant", "", "error", error="context"),
            msg(2, "user", "A"), msg(3, "assistant", "", tools=json.dumps(steps)),
            msg(4, "user", "B"), msg(5, "assistant", "C", "stopped")]
    doc = {"id": "d", "kind": "document", "name": "x.txt", "text": "текст"}
    photo = {"kind": "image", "media_id": "p", "name": "p.png"}
    files = {"0": [doc], "2": [doc, photo], "4": [photo]}
    oversized = set()
    refused = same("refused_turns", rows, "m", ("offline",), "context", oversized)
    assert refused == oversized == {"0"}
    visible = same("sent_documents", rows, files, "5", refused)
    assert same("excerpt_candidates", visible, 1, 2.0) == ["d"]
    args = (rows, files, "5", (refused, oversized, "skipped {}"))
    for head in (None, ("head", 1), ("head", 4)):
        messages, ids = same("compose_history", *args, head, (None, {"d": "кратко"}),
                             (chat_core._document, lambda step: step["text"]))
        assert len(messages) == len(ids)
    turns = [{"role": "user", "content": "old\n\nnew\n\nprompt"}]
    for skill in (None, ("1", "old"), ("2", "new")):
        same("summary_turns", turns, [["2"]], ("old\n\n", "summary", 1, ("1", "old")), skill)
    assert turns[0]["content"].startswith("old")


def test_job_history_merges_sections_and_speech_chats_stably():
    for seen in (None, float("nan"), -1, 1500, 9800):
        same("job_window", 10000, seen, 6000, 3600, 8000)
    entries = [dict(id="p", state="done", created=10, finished=12),
               dict(id="r", state="working", created=8, finished=None)]
    media = [dict(id="m", section="media", started=9, finished=None)]
    sections = {"photo": entries, "video": entries, "ocr": []}
    history = same("job_history", sections, media, 0, 10)
    same("job_history", sections, media, 2, 2)
    same("job_lists", history, [dict(id="chat", started=8, finished=None)], 1)
    jobs = [dict(chat_id="c", id=str(n), state=state, queued=queued, created=n)
            for n, (state, queued) in enumerate([("queued", 10), ("working", 20), ("queued", None)])]
    ended = [dict(jobs[0], chat_id="done", state="done"), dict(jobs[1], chat_id="done", state="error"), jobs[2]]
    same("speech_jobs", jobs, ended)
    gallery = [dict(mcp_job_id="m", id="x", created=5, model="", tool="gen", status=state, finished=end, error=None)
               for state, end in [("completed", 8), ("cancelled", 10), ("waiting_gpu", None), ("unknown", 12)]]
    same("gallery_jobs", gallery, "photo", "Картинка", ("waiting_gpu",), "/images/{}/cancel")
    row = dict(id="x", progress=5, state="queued", seed=None, prompt="", prompt_source="s", detail="d")
    for data in ({"progress": True, "seed": 0}, {"progress": 10**50, "status": "completed", "detail": " "},
                 {"progress": -1, "prompt": "новый", "seed": 7, "status": "in_progress"}):
        same("video_update", row, data, ("queued", "in_progress"))
    for n in range(2, 17):
        same("series_strengths", 1.0, 0.05, n)
    for engine in (reference, core):
        for n in (0, 1):
            with pytest.raises(ValueError):
                engine.series_strengths(1.0, 0.05, n)


def test_progress_tracks_independent_phases_retry_and_repeated_completion():
    statuses = [{}, {}]
    trackers = [engine.TransferProgress(status) for engine, status in zip((core, reference), statuses)]
    events = ['studio:begin 80 audio "Файл"', "studio:step h264 aac downloading 35.5%",
              "Retrying (1/3)", "studio:step none aac finished 100%", "merge",
              'studio:done "file.mp4"\t"Youtube"\t"test"', 'studio:done "file.mp4"',
              'studio:begin 0 - "Следующий"', "studio:step h264 aac downloading 7.3%",
              "  [##........] 20%  clip.mov", "unrelated"]
    for line in events:
        if line == "merge":
            for tracker in trackers:
                tracker.merging(b"out_time_us=12345000\r\n", 2, 7)
        else:
            assert trackers[0].accept(line, 2, 7, None) == trackers[1].accept(line, 2, 7, None)
        assert statuses[0] == statuses[1] and trackers[0].current == trackers[1].current
    for tracker in trackers:
        tracker.begin("clip", False, 0)
        tracker.accept("Duration: 00:01:03.5", 1, 2, {"start": "00-00-03"})
        tracker.accept("out_time_us=5500000", 1, 2, {})
    assert trackers[0].duration == trackers[1].duration == 60.5
    assert statuses[0] == statuses[1]
