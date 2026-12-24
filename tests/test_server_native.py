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
