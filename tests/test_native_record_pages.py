"""Курсоры, связанные файлы, доступ и очереди. Сравнение запросов вместе с параметрами."""
import json

import pytest

from studio_native import core, reference


def same(name, *args):
    value = getattr(core, name)(*args)
    assert value == getattr(reference, name)(*args)
    return value


def test_standard_json_bytes_numbers_encodings_and_errors():
    text = '{"имя":"я𐐷","a":null,"n":-11,"a":[1e-100,1.05e-22,18446744073709551618,-0.0,true,false]}'
    for data in (text, text.encode(), bytearray(text.encode()), text.encode("utf-16"), text.encode("utf-32"),
                 text.encode("utf-8-sig"), '"\udfff"', r'"\ud800"', r'"\ud83d\ude00"', "[Infinity,-Infinity,NaN]",
                 "[" * 155 + "1" + "]" * 155):
        decoded = same("json_decode", data)
        for width in (0, 1, 2):
            assert core.json_encode(decoded, indent=width, ensure_ascii=False) == json.dumps(
                decoded, ensure_ascii=False, indent=width)
    for data in (None, {}, "00", "1e", "0e-X", '{"bad":}', "[]{}", b"\xff", b'"\xc0\x80"', '"\t"'):
        with pytest.raises((TypeError, ValueError, RecursionError)) as expected:
            reference.json_decode(data)
        with pytest.raises(type(expected.value)) as actual:
            core.json_decode(data)
        if not isinstance(actual.value, RecursionError):
            assert actual.value.args == expected.value.args


def test_decode_and_encode_regular_json_without_python_codec(monkeypatch):
    if core is reference:
        pytest.skip("нужно ядро Rust")
    data = {"Данные": [123, "🙂", None, True, 2**91, 1.5e-30]}
    text = json.dumps(data, ensure_ascii=False, indent=2)
    for name in ("loads", "dumps"):
        monkeypatch.setattr(json, name, lambda *_a, **_kw: pytest.fail("вызов Python для обычного JSON"))
    assert core.json_decode(text) == core.json_decode(text.encode()) == data
    assert core.json_encode(data, ensure_ascii=False, indent=2) == text


def test_archive_query_cursors_and_ids_are_separate_values():
    rows = [{"id": "файл'?", "created": 3}, {"id": "id2", "created": 3}]
    for last in (None, *rows):
        same("archive_page", "translations", 4, " AND deleted IS NULL", last, 2)
        same("archive_gallery_page", "SELECT * FROM videos", 4, last, 2)
    for kind in ("scans", "translations", "voices", "transcripts"):
        sql, args = same("archive_parts", kind, 2, rows, "s.deleted IS NULL")
        assert sql.count("?") == len(args) and rows[0]["id"] not in sql
    same("archive_protected", "translations", 4, rows, "protected")
    same("archive_sources", {42, 13})
    same("search_snippets", [{"doc": 30}, {"doc": 9}], ("[", "]"), 25, '"запрос"')
    same("search_models", 4, "id IN (?,?)", "deleted IS NULL")
    same("activity_replies", 4, {"a": 2, "b": 3})
    same("activity_gallery", "SELECT * FROM images")
    for model in ("large", None, ""):
        same("activity_typical", "images", "model", model, 20)
        same("activity_typical", "speeches", None, model, 20)
    for duration in (None, 0, 10.1, 70, 70.001):
        same("activity_minutes", duration, 20., 10.)


def test_scopes_and_protected_origins():
    import lock_policy

    same("media_scope_query", 7, "file-id", lock_policy.MEDIA_SOURCES)
    for closed in (["ocr"], ["chat", "translate", "speech", "photo"], sorted(lock_policy.MEDIA_SOURCES)):
        same("restricted_query", closed, lock_policy.MEDIA_SOURCES)
    row = dict(user_id=8, disabled=False, expires=201, screen_lock=True, screen_lock_timeout=90,
               seen=10, screen_lock_sections='["chat"]')
    for now in (100, 105, 106, 200, 201):
        for sections in (None, [], ["chat", "code"], ["code"], ["security"]):
            same("stream_session", row, 8, now, 5, sections)
            assert not same("stream_session", row, 9, now, 5, sections)
    assert same("section_protected", row, "security")
    assert not same("section_protected", row, "translate")


def test_owner_filters_and_event_windows():
    for owner in (None, 123):
        for scoped in (True, False):
            same("section_rows", owner, "chat", scoped, "enabled = ?", (1,))
            for single in (True, False):
                same("connection_rows", "id, user_id", owner, single, 22, scoped, " AND enabled = ?", (1,))
        for table in ("users", "connections"):
            same("section_update", table, {"name": "a?", "misc": 5}, 18, owner)
    for before in (None, 0, 2**70):
        same("event_page", 4, 25, before, None)
        same("event_page", 4, 25, None, core.device_event_filter(before, "enroll,offline", 3))
    same("event_prune", 4, frozenset({"login_fail", "totp_fail"}), 200)
