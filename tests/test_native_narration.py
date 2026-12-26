"""Карточки голосов и сохранение предыдущего результата при повторной озвучке."""
from copy import deepcopy
from itertools import count
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    original = deepcopy(args)
    expected = getattr(reference, name)(*original)
    result = getattr(core, name)(*args)
    assert result == expected and original == args
    return result


def test_voice_selection_and_active_sample():
    rows = [dict(id=str(i), name=name, ref_text="текст", duration=5, media_id=i, created=2., sample_count=3)
            for i, name in enumerate(("Ёлка", "елка", "Е\u0308лка", "аист"))]
    assert [r["id"] for r in same("voice_catalog", rows)["items"]] == ["3", "0", "1", "2"]
    assert same("voice_first", rows) == ("3", "аист")
    assert [r["active"] for r in same("voice_details", rows[1], rows, "revision")["samples"]] == [False, True, False, False]
    for presets in ({}, {"a": "A", "b": "B"}):
        for last in (None, {"voice": "b"}, {"voice": "c"}):
            same("voice_default", presets, last, True, "base")
            same("voice_default", presets, last, False, "base")
        same("speech_service_voice", presets, "b")
    for module in (reference, core):
        with pytest.raises(ValueError, match="Выберите голос"):
            module.speech_service_voice({"a": "A"}, "b")


def test_speech_replacement_outcome_preserves_previous_columns():
    row = {"previous": '{"text":"before","state":"done","duration":12}', "previous_media_id": "old"}
    extra = {"media_id": "new"}
    for state in ("done", "cancelled", "error"):
        result = same("speech_outcome", row, state, "detail", 6., extra, "kept")
        cols, dropped = result
        assert cols["media_id"] == ("new" if state == "done" else "old")
        assert dropped == ("old" if state == "done" else None)
        assert cols["previous"] is None and cols["previous_media_id"] is None
        assert list(cols) == list(reference.speech_outcome(row, state, "detail", 6., extra, "kept")[0])
    same("speech_outcome", None, "error", "detail", 3., {}, "kept")
    same("speech_outcome", {"previous": None}, "cancelled", "detail", 4., {}, "kept")


def test_queue_respects_external_cap_and_reuses_chat():
    for value in (True, 0, None, 2, 1 << 100):
        same("speech_capacity", {"schema": {"properties": {"text": {"maxLength": value}}}}, 20)
        same("asr_tool_seconds", {"_meta": {"studio/limits": {"max_seconds": value}}})
    for value in ("ru", "en", "auto", None, ""):
        same("asr_language", value, ("ru", "en"))
    for source in ({"arguments": {}}, {"arguments": {"voice": "old"}, "voice_id": "a"}):
        same("speech_options", source, "ru", "b")
    same("speech_input", " \nИ\u0306 \x1c", 1)
    for chat in (None, {"chat_id": "old", "chat_created": 1.}):
        def queue(module):
            counter = count()
            return module.speech_queue("Первый. Второй. Третий.", 10, True, chat, 2., .001, lambda: str(next(counter)))
        rows = queue(core)
        assert rows == queue(reference) and len(rows) == 3 and rows[0][3] == ("old" if chat else "0")
    assert same("speech_queue", "a" * 257, 1, True, None, 2., .001, None) is None


def test_speech_cards_and_names():
    row = {key: key for key in ("id", "chat_id", "voice_name", "connection_id", "language", "text", "voice", "model",
                                "state", "media_id", "duration", "created", "finished", "detail")}
    for state in ("queued", "working", "done"):
        for position in (None, 3):
            same("speech_card", row | {"state": state}, SimpleNamespace(stage="current", ready=2), position,
                 "в очереди", lambda _: "first")
    same("speech_ready", [row | {"state": "done"}, row, row | {"state": "done", "media_id": None}])
    for text in (" a\n.b / :*?|\tс  ", "... ", "🥁  час", "\x01", ".a\x00..."):
        for limit in (1, 4, 30):
            same("speech_filename", text, limit)


def test_dubbing_bounds_and_audio_blocks():
    cues = [(i, i + 1, str(i)) for i in range(13)]
    assert list(map(len, same("dub_batches", cues))) == [6, 6, 1]
    for compact in ("", " коротко \n --> ", "слишком длинная и подробная запись"):
        same("dub_compact", "Проверка сокращения", compact)

    def audible(module, n):
        blocks = iter([b"\x00\x7f" * 500] * n + [b"\0" * 1000] * (11 - n))
        return module.dub_audible(2, 1, 2000, 5500, 2.75, lambda size: next(blocks, b""))

    for n in (0, 1, 2, 11):
        assert audible(core, n) == audible(reference, n)
    assert not same("dub_audible", 2, 1, 1000, 1200, 1, None)
