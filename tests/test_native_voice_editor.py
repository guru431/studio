"""Использование черновика голоса, ревизия образца и восстановление."""
from types import SimpleNamespace

from studio_native import core


def test_voice_rows_are_scoped_and_single_missing_id_never_lists_records(golden):
    for many in (True, False):
        for ident in (None, "id"):
            sql, keys = golden(core.voice_query, 17, ident, "live", many)
            assert "user_id = ?" in sql and keys[-1] == 17 and (len(keys) == 1) is many
            sql, keys = golden(core.voice_sample_query, 17, "voice", ident, "live", many)
            assert keys[-2:] == ("voice", 17) and (len(keys) == 2) is many
    golden(core.voice_insert, "id", 1, "name", "text", "media", 12., 3.)
    golden(core.voice_add, 1, "id", "sample", "text", "media", 12., 3.)
    golden(core.voice_order, {"id": "sample", "voice_id": "id"})
    golden(core.voice_retired, ["s1", "s2"], 3.)


def test_voice_replacement_protects_active_sample_and_never_removes_the_last(golden):
    voice = dict(media_id="original", sample_count=2)
    sample = dict(id="sample", ref_text="тест", duration=10, media_id="original")
    golden(core.voice_activate, 3, "v", sample)
    assert core.voice_samples_index([sample]) == {"sample": sample}
    assert golden(core.voice_replace, voice, sample, sample, "new", "text", 20.)[-1]
    stale = dict(sample, media_id="updated")
    assert core.voice_replace(voice, sample, stale, "new", "text", 20.) is None
    assert golden(core.voice_drop, voice, sample, lambda: 10.)[-1]
    assert core.voice_drop(dict(voice, sample_count=1), sample, None) is None
    assert not golden(core.voice_restore_allowed, 2, [("v", 9)], lambda *_: voice, 10)
    assert golden(core.voice_probe_error, SimpleNamespace(kind="srvllm"), {2}, 2)["code"] == "busy"


def test_voice_draft_is_reusable_only_while_unclaimed():
    draft = ("a", 9.)
    assert core.voice_draft_payload(3, "a", 9., 10, 4) == '["voice-draft", 3, "a", 9.0, 14]'
    assert core.voice_live_draft(draft, 3, lambda *_: False, None) is None
    assert core.voice_live_draft(draft, 3, lambda *_: True, lambda *_: True) is None
    assert core.voice_live_draft(draft, 3, lambda *_: True, lambda *_: False) == draft
    result = core.voice_retirement(3, ["a", "missing", "used"], lambda _, mid: mid == "used",
                  lambda mid, _: (mid, "item.wav") if mid == "a" else None)
    assert result == ([('a', 'item.wav')], [('a',)])
    assert result == ([("a", "item.wav")], [("a",)])
