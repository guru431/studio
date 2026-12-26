"""Сверка оформления каталога разделов, выбора модели и сборки llm_ask."""
from copy import deepcopy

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


def test_section_cards_and_choices_from_service_declarations():
    tools = [dict(name="image_describe", schema={}), dict(name="image_edit", schema={}),
             dict(name="generate_image", schema=dict(properties=dict(model=dict(type="string")))),
             dict(name="image_edit", schema=dict(properties=dict(model=dict(type="string", default=None))))]
    data = {"services": {"vision": {"model": "V"}, "video": {"model_limits": {"Z": {}}},
                         "tts": {"models": ["X", "X", " Y ", None, "Y"]}, "ocr": {"model": "O"}},
            "declarations": {"images": {"data": [{"id": name} for name in ("X", "Z", "Q")]}}}
    card = same("section_card", dict(name="transcribe", title="😀" * 200, description="\udc00"),
                {}, {"file": "audio"}, True, 2**90, 300)
    assert card["limits"]["max_seconds"] == 300 and card["description"] == "?"
    for section in ("photo", "ocr", "speech", "translate", "video"):
        candidates, describers = same("section_candidates", section, deepcopy(tools))
        same("section_declarations", section, candidates, describers, data, 8, 8)
        if section == "photo":
            assert candidates[0]["models"] == ["X", "Q"] and describers[0]["models"] == ["V"]
        if section == "speech":
            assert candidates[0]["models"] == ["X", "Y"]


def test_model_modes_choose_only_declared_or_eligible_models():
    entries = {"a": {"mode": " CHAT "}, "b": {"model_info": {"mode": "Embedding"}}, "c": {}, "d": {}}
    for model in ({}, {"type": "string"}, {"default": "d"}, {"const": "d"}, {"enum": ["c", "a", "b", None]}):
        tool = {"schema": {"properties": {"model": model}}}
        modes, allowed = same("mcp_model_modes", entries, tool)
        for chosen in (None, [], ["a", "b", "c"]):
            for managing, has in ((True, False), (False, False), (False, True)):
                for services in ((set(), set(), False), ({"c"}, {"d"}, True)):
                    names = same("mcp_model_choices", modes, tool, allowed, chosen, managing, has, services)
                    assert "b" not in names


def test_catalogue_defaults_model_parameters_and_windows():
    entries = {"a": {"parameters": {"top_k": {"supported": False}}, "model_info": {"max_input_tokens": 40}},
               "b": {"context_length": True}}
    tool = {"schema": {"properties": {"top_k": {"default": 4}, "reasoning_effort": {"default": "low"}}}}
    item, windows = same("mcp_model_parameters", entries, tool, ["b", "a"], ["top_k"],
                         ("context_length", "max_input_tokens"))
    assert windows == {"b": None, "a": 40}
    assert item["model_parameters"]["b"]["top_k"]["default"] == 4
    assert item["model_parameters"]["a"]["top_k"]["supported"] is False
    assert "model_parameters" not in tool


def test_chat_override_budget_effort_toggle_and_tools():
    options = dict(tools=[{}], top_k=10, temperature=0.1, max_tokens=50, reasoning_effort="high")
    for effort in ({"enum": ["none", "low", "high"]}, {"enum": ["medium"]}, {}, {"const": "low"}):
        for toggle in ({"type": "boolean"}, {}, {"type": "boolean", "const": False}):
            for tokens in ({"maximum": 42.8}, {"maximum": 65, "minimum": 51}, {"enum": [42]}, {"maximum": True}):
                props = dict(tools=dict(type="array"), tool_choice={}, enable_thinking=toggle,
                             max_tokens=dict(type="integer", **tokens), reasoning_effort=dict(type="string", **effort))
                tool = {"schema": {"properties": props}, "model_parameters": {"m": {"top_k": {"supported": False}}}}
                for overrides in ({}, {"thinking": False}, {"thinking": True}):
                    result = same("mcp_chat_options", tool, "m", options | overrides, ["top_k", "temperature"],
                                  True, 128, (10**6, 64, 80))
                    assert result["tool_choice"] == "auto" and "top_k" not in result


def test_mcp_image_budget_checks_both_limits_in_codepoints():
    messages = [dict(content="text"), dict(content=[dict(type="text"), dict(type="image_url", image_url={"url": "😀аб"})])]
    assert same("mcp_image_budget", messages * 2, 3, 6)
    assert not same("mcp_image_budget", messages * 2, 3, 5)
    assert not same("mcp_image_budget", messages, 2, 6)
