"""Сравнение параметров моделей, профилей и ответов Studio с эталоном."""
from copy import deepcopy

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    original = deepcopy(args)
    expected = getattr(reference, name)(*original)
    result = getattr(core, name)(*args)
    assert result == expected
    assert args == original
    return result


def test_model_names_and_voice_boundaries():
    same("model_text", "Я😀\x7f")
    same("model_voices", {"😀" * 100: "Я" * 100})
    for name, value in [("model_text", "\ud800"), ("model_text", "a\n"), ("model_voices", {"a": "\x00"}),
                        ("model_voices", {"": "x"}), ("model_voices", {"\t": "x", "y": "z" * 101})]:
        with pytest.raises(ValueError) as expected:
            getattr(reference, name)(value)
        with pytest.raises(ValueError) as actual:
            getattr(core, name)(value)
        assert actual.value.args == expected.value.args


def test_wire_id_first_matching_operation_and_profile_priority():
    options = {"one": {"api_id": "wire", "format": "description"},
               "two": {"api_id": "", "format": "description"}, "empty": {}}
    for model in (*options, "unknown", None):
        same("model_api_id", options, model)
    assert same("model_operation", options, "description") == "one"
    assert same("model_operation", options, "unknown") is None
    profiles = {"example.org": "named"}
    for s06, kind, url in [(True, "srvllm", None), (False, "srvllm", None),
                           (False, "openai", "https://EXAMPLE.ORG:8443/v1"), (False, "openai", "https://example.net")]:
        same("provider_profile", s06, kind, url, profiles)


def test_preset_order_json_and_visible_fields():
    rows = [dict(id="b", created=12, name="Тест", params='{"prompt":"Я","strength":0.1}', user_id=1),
            dict(id="a", created=12, name="Clip", params='{"parts":[null,1,false]}', section="media")]
    assert [row["id"] for row in same("preset_items", rows)] == ["b", "a"]
    assert same("preset_items", []) == []


def test_cli_config_boundaries_aliases_and_profiles():
    models = {"model": "MAIN", "small": "SMALL", "opus": "OPUS"}
    efforts = ("low", "high")
    data = dict(model="a:1.x_y-z/@+[]", vision_model=None, effort="low", context=100, output=100, compact=99,
                aliases={"small": "b", "opus": ""}, timeout_ms=123, disable_traffic=True,
                disable_telemetry=False, disable_cost_warnings=True)
    assert same("cli_config_error", data, models, efforts) is None
    for changes in (dict(model="a" * 300), dict(model="a" * 301), dict(model="_x"), dict(model="м"),
                    dict(vision_model=""), dict(vision_model="main"), dict(effort="x"), dict(aliases={"model": ""}),
                    dict(aliases={"x": ""}), dict(aliases={"small": "a b"}), dict(compact=100), dict(output=101)):
        same("cli_config_error", data | changes, models, efforts)
    for flag in (True, False):
        env = same("cli_profile", dict(data, disable_traffic=flag), models)["env"]
        assert env["MAIN"] == env["OPUS"] and env["SMALL"] == "b"
        assert all(isinstance(value, str) for value in env.values())
    for effort, vision in [(None, None), ("high", "main"), (None, "other")]:
        same("cli_android_profile", data, effort, vision)
    same("cli_catalog", data["model"], data["effort"], data["context"], efforts)


def test_cli_probe_status_and_message_shape():
    for status in (401, 403, 429, 200):
        same("cli_probe_content", status, None)
    for body in ([], {}, {"type": "error", "content": []}, {"type": "message", "content": {}},
                 {"type": "message", "content": []}, {"type": "message", "content": [{"text": "OK"}]}):
        same("cli_probe_content", 200, body)
