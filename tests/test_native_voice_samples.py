"""Образцы голоса и атомарные изменения набора."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference


def same(fn, *args):
    out = getattr(core, fn)(*args)
    assert out == getattr(reference, fn)(*args)
    return out


def test_new_voice_first_sample_is_generated_by_trigger():
    rows = [("a", "текст", "wav", 6.2, 1), ("b", "слова", "wav2", 5., 2)]
    create, writes, removed = same("voice_batch_queries", 4, "a", "Голос", rows, {}, 0, True)
    assert create[1][0] == "a" and len(writes) == 1 and not removed
    assert writes[0][2][:3] == ("b", "a", 4)
    old = {"a": {"media_id": "original"}, "c": {"media_id": "old"}}
    create, writes, removed = same("voice_batch_queries", 4, "a", "Голос", rows, old, 1, False)
    assert create is None and removed == {"c"}
    assert writes[0][0] is old["a"] and writes[-1][2][-1] == "a"
    sample = dict(voice_id="a", user_id=4, ref_text="текст", media_id="wav", duration=5.)
    same("voice_archive", sample, "archived", 5.2)
    same("voice_restore_counts", 4, ["a", "b"])
    assert same("voice_media", sample, [("wav",), ("new",)]) == {"wav", "new"}


def test_draft_binding_expiry_and_revision():
    for purpose in ("voice-draft", "other"):
        for uid in (1, 2):
            for now in (9, 10, 11):
                same("voice_draft_info", [purpose, 2, "wav", 10., 10], uid, now)
    assert same("voice_draft_ids", ["a", "b", "a"], lambda t: ("m", 1) if t == "a" else None) == {"m"}
    row = dict(name="Лиса", media_id="w")
    same("voice_revision", row, [("id", "текст", 5.3, None)])
    assert same("voice_sample_title", row, 3) == "Лиса · 3"


def test_title_selection_and_asr_length():
    body = SimpleNamespace(name="  Голос🙂 ", samples=[1], selected=0)
    assert same("voice_title", body.name, 6) == "Голос🙂"
    assert same("voice_batch_title", body, 6, 1) == "Голос🙂"
    for text in ("", "🙂", "яя"):
        same("voice_asr_error", text, 1)
    for n, pos in ((5, 0), (6, 1)):
        body.selected = pos
        with pytest.raises(ValueError) as expected:
            reference.voice_batch_title(body, n, 2)
        with pytest.raises(ValueError) as actual:
            core.voice_batch_title(body, n, 2)
        assert actual.value.args == expected.value.args
