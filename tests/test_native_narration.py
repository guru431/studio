"""Карточки голосов и сохранение предыдущего результата при повторной озвучке."""
from itertools import count
from types import SimpleNamespace

import pytest

from studio_native import core


def test_voice_selection_and_active_sample(golden):
    rows = [dict(id=str(i), name=name, ref_text="текст", duration=5, media_id=i, created=2., sample_count=3)
            for i, name in enumerate(("Ёлка", "елка", "Е\u0308лка", "аист"))]
    assert [r["id"] for r in golden(core.voice_catalog, rows, track=True)["items"]] == ["3", "0", "1", "2"]
    assert golden(core.voice_first, rows, track=True) == ("3", "аист")
    assert [r["active"] for r in golden(core.voice_details, rows[1], rows, "revision", track=True)["samples"]] == [False, True, False, False]
    for presets in ({}, {"a": "A", "b": "B"}):
        for last in (None, {"voice": "b"}, {"voice": "c"}):
            golden(core.voice_default, presets, last, True, "base", track=True)
            golden(core.voice_default, presets, last, False, "base", track=True)
        golden(core.speech_service_voice, presets, "b", track=True)
    with pytest.raises(ValueError, match="Выберите голос"):
        core.speech_service_voice({"a": "A"}, "b")


def test_speech_replacement_outcome_preserves_previous_columns(golden):
    row = {"previous": '{"text":"before","state":"done","duration":12}', "previous_media_id": "old"}
    extra = {"media_id": "new"}
    for state in ("done", "cancelled", "error"):
        result = golden(core.speech_outcome, row, state, "detail", 6., extra, "kept", track=True)
        cols, dropped = result
        assert cols["media_id"] == ("new" if state == "done" else "old")
        assert dropped == ("old" if state == "done" else None)
        assert cols["previous"] is None and cols["previous_media_id"] is None
        golden.check("speech_outcome", list(cols))
    golden(core.speech_outcome, None, "error", "detail", 3., {}, "kept", track=True)
    golden(core.speech_outcome, {"previous": None}, "cancelled", "detail", 4., {}, "kept", track=True)


def test_queue_respects_external_cap_and_reuses_chat(golden):
    for value in (True, 0, None, 2, 1 << 100):
        golden(core.speech_capacity, {"schema": {"properties": {"text": {"maxLength": value}}}}, 20, track=True)
        golden(core.asr_tool_seconds, {"_meta": {"studio/limits": {"max_seconds": value}}}, track=True)
    for value in ("ru", "en", "auto", None, ""):
        golden(core.asr_language, value, ("ru", "en"), track=True)
    for source in ({"arguments": {}}, {"arguments": {"voice": "old"}, "voice_id": "a"}):
        golden(core.speech_options, source, "ru", "b", track=True)
    golden(core.speech_input, " \nИ\u0306 \x1c", 1, track=True)
    for chat in (None, {"chat_id": "old", "chat_created": 1.}):
        def queue(module):
            counter = count()
            return module.speech_queue("Первый. Второй. Третий.", 10, True, chat, 2., .001, lambda: str(next(counter)))
        rows = queue(core)
        golden.check("speech_queue_rows", rows)
        assert len(rows) == 3 and rows[0][3] == ("old" if chat else "0")
    assert golden(core.speech_queue, "a" * 257, 1, True, None, 2., .001, None, track=True) is None


def test_speech_cards_and_names(golden):
    row = {key: key for key in ("id", "chat_id", "voice_name", "connection_id", "language", "text", "voice", "model",
                                "state", "media_id", "duration", "created", "finished", "detail")}
    for state in ("queued", "working", "done"):
        for position in (None, 3):
            golden(core.speech_card, row | {"state": state}, SimpleNamespace(stage="current", ready=2), position,
                 "в очереди", lambda _: "first", track=True)
    golden(core.speech_ready, [row | {"state": "done"}, row, row | {"state": "done", "media_id": None}], track=True)
    for text in (" a\n.b / :*?|\tс  ", "... ", "🥁  час", "\x01", ".a\x00..."):
        for limit in (1, 4, 30):
            golden(core.speech_filename, text, limit, track=True)


def test_dubbing_bounds_and_audio_blocks(golden):
    cues = [(i, i + 1, str(i)) for i in range(13)]
    assert list(map(len, golden(core.dub_batches, cues, track=True))) == [6, 6, 1]
    for compact in ("", " коротко \n --> ", "слишком длинная и подробная запись"):
        golden(core.dub_compact, "Проверка сокращения", compact, track=True)

    def audible(module, n):
        blocks = iter([b"\x00\x7f" * 500] * n + [b"\0" * 1000] * (11 - n))
        return module.dub_audible(2, 1, 2000, 5500, 2.75, lambda size: next(blocks, b""))

    for n in (0, 1, 2, 11):
        golden.check("audible", audible(core, n))
    assert not golden(core.dub_audible, 2, 1, 1000, 1200, 1, None, track=True)
