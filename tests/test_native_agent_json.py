"""Три вида JSON моста должны совпадать побайтно с форматами Python."""
import json
import math

import pytest

from studio_native import core, reference


pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_server_json_matches_python_for_compact_indented_and_legacy_inputs():
    nested = {"я": [], "a": [["x\x00\n", -0.0], {}, {"word": "🌳", "val": 1.0e-12}], "街": (None, True)}
    deep = ["seed"]
    for _ in range(40):
        deep = [deep]
    for value in (nested, deep, {}, [], "e\ud800", {2: "old"}, [1 << 100, -11], float("nan")):
        for ascii_only in (True, False):
            for options in ({}, {"separators": (",", ":")}, {"indent": 1}, {"indent": 1, "sort_keys": True},
                            {"indent": 1, "separators": (",", ":")}, {"sort_keys": True}, {"indent": 2}):
                assert core.json_encode(value, ensure_ascii=ascii_only, **options) == json.dumps(
                    value, ensure_ascii=ascii_only, **options)
    with pytest.raises(ValueError):
        core.json_encode([math.inf], allow_nan=False)


def _same(value):
    assert core.bridge_json_bytes(value) == reference.bridge_json_bytes(value)
    assert core.bridge_socket_text(value, json.dumps) == reference.bridge_socket_text(value, json.dumps)
    assert core.bridge_sse("ev", value) == reference.bridge_sse("ev", value)


def test_sorted_mirror_trees_preserve_digest_across_key_order():
    rows = {"🚲": ["file", "a" * 64, 6, 0], "\ue000": ["dir", None, 0, None], "a": [["name", "я"]]}
    first = [1, "example", {"root": "abc", "name": "x"}, 12.5, None, rows]
    second = first[:-1] + [dict(reversed(rows.items()))]
    for data in (first, second, {"bad\ud800": 1}, [rows] * 600):
        assert core.mirror_json(data) == reference.mirror_json(data)
        assert core.mirror_digest(data) == reference.mirror_digest(data)
    assert core.mirror_digest(first) == core.mirror_digest(second)


def test_native_json_control_sequences_non_bmp_and_numeric_formats():
    escapes = "".join(map(chr, range(256))) + "я ·\u2028🚲\U0010ffff"
    _same({escapes: [None, -23, 1 << 60, True, False, -0.0, 1.0e-8, 1.3e21, (), {}, [], ""]})
    _same({"k": "snapshot", "chat": "a"*36, "data": "A"*65536, "русский": "текст\n«пример»"})

    def unexpected_fallback(*args, **kwargs):
        pytest.fail("обычный кадр должен кодироваться в Rust")

    frame = {"n": 123.0, "data": (escapes, None, False)}
    assert core.bridge_socket_text(frame, unexpected_fallback) == json.dumps(frame, ensure_ascii=False)


def test_json_number_boundaries_and_string_escape_order():
    numbers = [-(1 << 64), -(1 << 63), (1 << 63) - 1, 1 << 63, 1 << 512,
               5e-324, -0.0, -1.7976931348623157e308, 1.2345678901234567]
    for number in numbers:
        value = {"я": [number, "A\nЯ\r🚲\x7f"], "0": True, "🚲": {"β": -number}}
        _same(value)
        assert core.mirror_json(value) == reference.mirror_json(value)
        assert core.mirror_digest(value) == reference.mirror_digest(value)


def test_legacy_windows_paths_deep_objects_and_non_string_keys():
    _same({"\udc00": "a\ud800b", "b": "🚲"})
    _same({None: "x", 50: 2**100, -1.5: False})
    nested = 1
    for _ in range(140):
        nested = [nested]
    _same(nested)


def test_browser_refuses_nonfinite_numbers_or_cycles():
    for value in (math.inf, -math.inf, math.nan):
        assert core.bridge_socket_text([value], json.dumps) == json.dumps([value], ensure_ascii=False)
        with pytest.raises(ValueError):
            core.bridge_json_bytes({"n": value})
        with pytest.raises(ValueError):
            core.bridge_sse("ev", [value])
    cyclic = []
    cyclic.append(cyclic)
    with pytest.raises(ValueError):
        core.bridge_json_bytes(cyclic)
