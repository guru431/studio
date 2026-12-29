"""Проверка параметров моделей, профилей и ответов Studio."""

import pytest

from studio_native import core


def test_model_names_and_voice_boundaries(golden):
    golden(core.model_text, "Я😀\x7f", track=True)
    golden(core.model_voices, {"😀" * 100: "Я" * 100}, track=True)
    for name, value in [("model_text", "\ud800"), ("model_text", "a\n"), ("model_voices", {"a": "\x00"}),
                        ("model_voices", {"": "x"}), ("model_voices", {"\t": "x", "y": "z" * 101})]:
        with pytest.raises(ValueError) as caught:
            getattr(core, name)(value)
        golden.check("error_args", caught.value.args)


def test_wire_id_first_matching_operation_and_profile_priority(golden):
    options = {"one": {"api_id": "wire", "format": "description"},
               "two": {"api_id": "", "format": "description"}, "empty": {}}
    for model in (*options, "unknown", None):
        golden(core.model_api_id, options, model, track=True)
    assert golden(core.model_operation, options, "description", track=True) == "one"
    assert golden(core.model_operation, options, "unknown", track=True) is None
    profiles = {"example.org": "named"}
    for s06, kind, url in [(True, "srvllm", None), (False, "srvllm", None),
                           (False, "openai", "https://EXAMPLE.ORG:8443/v1"), (False, "openai", "https://example.net")]:
        golden(core.provider_profile, s06, kind, url, profiles, track=True)


def test_preset_order_json_and_visible_fields(golden):
    rows = [dict(id="b", created=12, name="Тест", params='{"prompt":"Я","strength":0.1}', user_id=1),
            dict(id="a", created=12, name="Clip", params='{"parts":[null,1,false]}', section="media")]
    assert [row["id"] for row in golden(core.preset_items, rows, track=True)] == ["b", "a"]
    assert golden(core.preset_items, [], track=True) == []


def test_cli_config_boundaries_aliases_and_profiles(golden):
    models = {"model": "MAIN", "small": "SMALL", "opus": "OPUS"}
    efforts = ("low", "high")
    data = dict(model="a:1.x_y-z/@+[]", vision_model=None, effort="low", context=100, output=100, compact=99,
                aliases={"small": "b", "opus": ""}, timeout_ms=123, disable_traffic=True,
                disable_telemetry=False, disable_cost_warnings=True)
    assert golden(core.cli_config_error, data, models, efforts, track=True) is None
    for changes in (dict(model="a" * 300), dict(model="a" * 301), dict(model="_x"), dict(model="м"),
                    dict(vision_model=""), dict(vision_model="main"), dict(effort="x"), dict(aliases={"model": ""}),
                    dict(aliases={"x": ""}), dict(aliases={"small": "a b"}), dict(compact=100), dict(output=101)):
        golden(core.cli_config_error, data | changes, models, efforts, track=True)
    for flag in (True, False):
        env = golden(core.cli_profile, dict(data, disable_traffic=flag), models, track=True)["env"]
        assert env["MAIN"] == env["OPUS"] and env["SMALL"] == "b"
        assert all(isinstance(value, str) for value in env.values())
    for effort, vision in [(None, None), ("high", "main"), (None, "other")]:
        golden(core.cli_android_profile, data, effort, vision, track=True)
    golden(core.cli_catalog, data["model"], data["effort"], data["context"], efforts, track=True)


def test_cli_probe_status_and_message_shape(golden):
    for status in (401, 403, 429, 200):
        golden(core.cli_probe_content, status, None, track=True)
    for body in ([], {}, {"type": "error", "content": []}, {"type": "message", "content": {}},
                 {"type": "message", "content": []}, {"type": "message", "content": [{"text": "OK"}]}):
        golden(core.cli_probe_content, 200, body, track=True)
