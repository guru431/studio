"""Пакеты озвучки, перенос старых расшифровок, редактор голоса."""
from types import SimpleNamespace as Record

import pytest

from studio_native import core, reference


def same(name, *args):
    value = getattr(core, name)(*args)
    assert value == getattr(reference, name)(*args)
    return value


def test_speech_batch_positions_and_notice():
    rows = [{"id": name, "state": state, "user_id": 7} for name, state
            in (("x", "done"), ("a", "queued"), ("b", "queued"))]
    order = lambda uid: [("b",), ("other",), ("a",)]
    render = lambda row, position: (row["id"], position)
    assert same("speech_batch", rows, order, render) == [("x", None), ("a", 3), ("b", 1)]
    same("speech_batch", rows[:1], lambda _: pytest.fail("unexpected queue read"), render)
    for before, ident in ((None, None), (0, "x"), (1, "")):
        same("speech_chat_cursor", 7, before, ident, 50)
    for mid in ("media", None):
        same("speech_previous", {"media_id": mid, "text": "Текст", "voice": "я"}, ("voice", "text"))

    def notices(api):
        failed = set()
        return [api.speech_notice(failed, "chat", state, pending) for state, pending in
                (("error", True), ("done", False), ("done", False), ("error", True), ("cancelled", False))], failed

    assert notices(core) == notices(reference) == ([None, True, False, None, None], set())


def test_speech_group_uses_segments_without_temporary_python_tuples():
    from speech import Segment

    parts = [Segment(i, i + 1, speaker, f"часть {i}") for i, speaker in enumerate(("a", "a", None, "b", "a"))]
    same("speech_group", parts, Segment)
    for status in (200, 404, 401):
        for value in (60, 59, True, "120", None, 2**70):
            same("speech_clip_limit", status, {"max_seconds": value}, 60)
    same("speech_release_models", {"a": {}, "b": {"format": "description"}})


def test_transcript_import_and_attachment():
    for stage in ("распознаю", "жду карту", "готово"):
        for t in (0, 5, 65, 3666):
            same("transcript_detail", Record(stage=stage, part="часть 2", stage_at=5), t)
    for raw in (None, "", "{", "[]", "false", '{"turns":[]}'):
        same("transcript_stored", raw)
    row = dict(id="id", user_id=2, tool="notes", model=None, error="", created=12, state="done",
               result_media_id=None, legacy=True, name="Тест.2.wav", duration=3601)
    item = dict(name="Аудио", playback="f", speakers=0, state="done", label="ответ", text="текст",
                source={"tool": "Тест"}, segments=[{"start": 1.0, "text": "Ёж"}])
    same("transcript_legacy_values", row, item)
    assert same("transcript_ready", row)
    same("transcript_stem", "a.b.mp3")
    name, text = same("transcript_attachment", row, "Пример 🌟", 100)
    assert name == "Тест.2.txt"
    assert same("transcript_attachment", row, "Пример 🌟", len(text) - 1) is None
    same("transcript_attachment_view", "id", name, "media", text, lambda messages: len(messages[0]["content"]))


def test_select_gateway_and_stage_sample_changes():
    gateway = Record(id=1, kind="srvllm")
    links = [Record(connection=gateway, models=[]), Record(connection=gateway, models=["a", "b"])]
    assert same("voice_gateway", None, lambda: links) == (1, "a")
    same("voice_gateway", (gateway, "b"), lambda: pytest.fail("unexpected links read"))
    plan = [("a", "text", "media", 6.5, 10), ("b", "second", "id", 5.1, 21)]
    for selected in (0, 1):
        changed, active, retired = same("voice_changes", plan, {}, selected, "a")
        assert len(changed) == 1 and changed[0][0] and not retired
        assert (active is None) == (selected == 0)
    old = {"a": {"media_id": "old"}, "b": {"media_id": "id"}, "c": {"media_id": "gone"}}
    changed, _, retired = same("voice_changes", plan, old, 0, None)
    assert changed[0][1] == old["a"] and changed[1][1] is None and retired == {"c"}
