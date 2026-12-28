"""Использование черновика голоса, ревизия образца и восстановление."""
from types import SimpleNamespace

from studio_native import core, reference


def same(name, *args):
    value = getattr(core, name)(*args)
    assert value == getattr(reference, name)(*args)
    return value


def test_voice_rows_are_scoped_and_single_missing_id_never_lists_records():
    for many in (True, False):
        for ident in (None, "id"):
            sql, keys = same("voice_query", 17, ident, "live", many)
            assert "user_id = ?" in sql and keys[-1] == 17 and (len(keys) == 1) is many
            sql, keys = same("voice_sample_query", 17, "voice", ident, "live", many)
            assert keys[-2:] == ("voice", 17) and (len(keys) == 2) is many
    same("voice_insert", "id", 1, "name", "text", "media", 12., 3.)
    same("voice_add", 1, "id", "sample", "text", "media", 12., 3.)
    same("voice_order", {"id": "sample", "voice_id": "id"})
    same("voice_retired", ["s1", "s2"], 3.)


def test_voice_replacement_protects_active_sample_and_never_removes_the_last():
    voice = dict(media_id="original", sample_count=2)
    sample = dict(id="sample", ref_text="тест", duration=10, media_id="original")
    same("voice_activate", 3, "v", sample)
    assert same("voice_samples_index", [sample]) == {"sample": sample}
    assert same("voice_replace", voice, sample, sample, "new", "text", 20.)[-1]
    stale = dict(sample, media_id="updated")
    assert same("voice_replace", voice, sample, stale, "new", "text", 20.) is None
    assert same("voice_drop", voice, sample, lambda: 10.)[-1]
    assert same("voice_drop", dict(voice, sample_count=1), sample, None) is None
    assert not same("voice_restore_allowed", 2, [("v", 9)], lambda *_: voice, 10)
    assert same("voice_probe_error", SimpleNamespace(kind="srvllm"), {2}, 2)["code"] == "busy"


def test_voice_draft_is_reusable_only_while_unclaimed():
    draft = ("a", 9.)
    assert same("voice_draft_payload", 3, "a", 9., 10, 4) == '["voice-draft", 3, "a", 9.0, 14]'
    assert same("voice_live_draft", draft, 3, lambda *_: False, None) is None
    assert same("voice_live_draft", draft, 3, lambda *_: True, lambda *_: True) is None
    assert same("voice_live_draft", draft, 3, lambda *_: True, lambda *_: False) == draft
    result = same("voice_retirement", 3, ["a", "missing", "used"], lambda _, mid: mid == "used",
                  lambda mid, _: (mid, "item.wav") if mid == "a" else None)
    assert result == ([("a", "item.wav")], [("a",)])
