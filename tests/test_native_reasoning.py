"""Паритет выбора параметров модели и полей страницы чата."""
import json

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    value = getattr(core, name)(*args)
    assert value == getattr(reference, name)(*args)
    return value


def test_reasoning_switch_overrides_and_provider_fallback():
    modes = (None, "", "template", "native", "router", "effort", "deepseek_effort")
    for mode in modes:
        for enabled in (0, 1):
            for effort, override in ((None, None), ("low", None), (None, "low"), ("high", "medium")):
                row = dict(thinking=enabled, effort=effort,
                           sampling=json.dumps({"reasoning_effort": override}) if override else None)
                same("reasoning_options", row, mode, False, None)
                if mode is None:
                    same("reasoning_options", row, mode, True, None)
                elif not mode:
                    for provider in ("openai", "openrouter"):
                        same("reasoning_options", row, mode, False, provider)


def test_dialog_settings_normalize_tools_and_hide_other_columns():
    row = dict(thinking=0, effort="low", sampling='{"temperature":0.0}', mcp_off="[7]",
               mcp_tools_off='{"03":["я","а","я"],"on":{"4":["b","a"]}}', user_id=42)
    for mode, levels in (("", []), ("template", ["low", "high"])):
        settings = same("dialog_settings", row, mode, levels, [3, 4], "on")
        assert settings["mcp_tools_off"] == {"3": ["а", "я"]}
        assert settings["mcp_tools_on"] == {"4": ["a", "b"]}
        assert "user_id" not in settings


def test_attachment_order_and_unique_transcripts():
    items = [dict(id=i, kind=kind, source_transcript_id=source) for i, (kind, source) in enumerate(
        [("document", 0), ("image", None), ("document", 0), ("document", 4)])]
    same("dialog_attachments", {})
    assert same("dialog_attachments", {"b": items[:2], "a": items[2:]}) == (items, [0, 2, 3], {0, 4})


def test_probe_only_first_matching_model_without_parameters():
    models = [dict(id="a"), dict(id="a", parameters={"top_k": 1}),
              dict(id="b", parameters={"temperature": 0}), dict(id="c", parameters={})]
    for model in ("missing", "a", "b", "c"):
        _, probe = same("model_probe", models, model)
        assert probe is (model in ("a", "c"))
    suggestions = [dict(title="Чат", text="Текст", source="other", extra=True)]
    assert same("profile_suggestions", suggestions) == [dict(title="Чат", text="Текст", source="profile")]
