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
