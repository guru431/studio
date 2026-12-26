"""Контракты подключений и профилей для Rust и эталонной реализации."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    original = deepcopy(args)
    expected = getattr(reference, name)(*original)
    actual = getattr(core, name)(*args)
    assert actual == expected
    assert args == original
    return actual


def invalid(name, *args):
    with pytest.raises(ValueError) as expected:
        getattr(reference, name)(*args)
    with pytest.raises(ValueError) as actual:
        getattr(core, name)(*args)
    assert actual.value.args == expected.value.args


def test_connection_card_and_section_order():
    order = ("chat", "video", "translate")
    conn = SimpleNamespace(id=1, name="Модели", kind="openai", base_url="https://example.org",
                           sections=frozenset({"translate", "chat", "unknown"}), proxied=True,
                           cleaner=False, s06=False, via_cleaner=True, routed=True)
    accepts = ["chat", "translate"]
    card = same("connection_view", conn, "", order, accepts, False, "")
    assert card["base_url"] == card["token_hint"] == ""
    assert card["sections"] == accepts
    assert same("connection_sections", ["translate", "chat", "chat"], set(accepts), order) == accepts
    invalid("connection_sections", ["video"], set(accepts), order)
    options = dict(chat={"я": dict(local=True, transcript=True, label="A")}, video={})
    assert same("moved_options", options) == dict(chat={"я": dict(label="A")}, video={})
    assert "local" in options["chat"]["я"]


def test_gateway_metadata_first_eligible_match_and_limit():
    def row(value):
        return dict(model_group="a", custom_metadata=dict(generation_parameters=value))

    def catalogue(value):
        if isinstance(value, list):
            raise RecursionError
        return {"temperature": value["t"]}

    good = row('{"t": 0.1}')
    rows = [None, dict(model_group="a"), dict(good, model_group="b"), row(3), row(" " * 4097), good]
    assert same("gateway_parameters", rows, "a", catalogue) == {"temperature": 0.1}
    for data in (None, {}, [row("{"), good], [row("[]"), good], [row(" " * 4096), good]):
        assert same("gateway_parameters", data, "a", catalogue) == {}


def test_profile_limits_serialization_and_model_overrides():
    for names in ([""], ["abc"], ["a", "b", "c"], ["x\x00"], ["\ud800"]):
        invalid("profile_models", dict.fromkeys(names), 2, 2)
    same("profile_models", {"😀я": {}, "б": {}}, 2, 2)
    data = dict(system_text=" \x1c", params={}, suggestions=[], model_params={"пусто": {}})
    assert same("profile_values", data) is None
    data.update(system_text="  Текст  ", params={"max_images": 1, "temperature": 1},
                suggestions=[dict(title="😀", text="Текст")])
    data["model_params"]["я"] = {"temperature": 0}
    row = dict(zip(data, same("profile_values", data), strict=True))
    assert row["system_text"] == "Текст" and row["model_params"] == '{"я": {"temperature": 0}}'
    for source in (None, row):
        same("profile_view", source, "openai")
        for model in (None, "я", "другая"):
            result = same("saved_params", source, model)
            if source:
                assert result == {"max_images": 1, "temperature": int(model != "я")}
    for provider in ("openai", "openrouter"):
        same("effort_params", provider, "high")
