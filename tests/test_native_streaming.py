"""Сверка обработки потока, лимитов, инструментов и кэшей чата."""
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


def test_thought_segments_hidden_pulses_loop_and_local_cut():
    limits = SimpleNamespace(STRAY_MAX=6, THINK_EVERY_SEC=2, REASONING_MAX=6, REASONING_CUT="…")

    def local(conn, model):
        return conn == model

    for enabled in (False, None, True):
        for conn in (None, "api", "local"):
            task = SimpleNamespace(stray=0, thought=-float("inf"), think_from=None, reasoning="", reasoning_cut=False,
                                   thinking=enabled, conn=conn, model="local")
            same("thought_fragment", task, "а😀", 0.0, limits, local)
            same("thought_fragment", task, "b", 1.0, limits, local)
            task.think_from = None
            same("thought_fragment", task, "вг", 2.0, limits, local)
            same("thought_fragment", task, "дё", 2.1, limits, local)


def test_usage_in_several_chunks_ignores_invalid_numbers():
    params, usage = {}, {}
    same("stream_usage", {"applied_parameters": {"min_p": True, "temperature": 0.4}}, params, usage)
    same("stream_usage", {"usage": {"prompt_tokens": 2**80}, "applied_parameters": {}}, params, usage)
    same("stream_usage", {"usage": {"completion_tokens": 7, "prompt_tokens": False}}, None, usage)
    assert params == {"temperature": 0.4} and usage == {"in": 2**80, "out": 7}
    prior = {"out": 100}
    same("accumulate_usage", prior, usage)
    assert prior == {"in": 2**80, "out": 107}
    same("chat_done", "done", 0.0, {"usage": prior, "total_ms": 8})
    same("chat_done", "stopped", None, None)


def test_complete_mcp_calls_clean_strings_and_check_indices():
    for tools in [None, "broken", [0, dict(id="x\ud800", function=dict(name="a", arguments="{}\udc00"))],
                  [None] * 64 + [{}], [dict(id="x" * 257)]]:
        output = []
        for module in reference, core:
            calls = module.ToolCalls()
            ok = module.reply_calls(calls, dict(tool_calls=tools))
            output.append((ok, calls.finish()))
        assert output[0] == output[1]


def test_round_budget_with_images_retry_and_refusals():
    specs = [dict(function=dict(name="search"))]
    messages = [dict(role="system", content="A"), dict(role="user", content=[dict(type="image_url", media_id="1")])]
    params = dict(max_completion_tokens=24, max_tokens=8, top_p=0.1)
    for mcp in (None, (2, 0, 3.0, 48), (5000, 9, 3.0, 48)):
        for thinking in (None, True, False):
            same("round_payload", params, "🌞", messages, specs, thinking, mcp)
    same("round_payload", {}, "test", [], [], None, None)
    same("compact_budget", messages, specs, params, 3.0, 512, 16, 0.92)
    for message in ("Tool_choice requires", "Doesn't support Function calling", "UNKNOWN", "tools\nnot enabled",
                    "Not supported: tools", "другая ошибка"):
        for builtin in (False, True):
            same("tool_refusal", message, builtin, ("unknown", "not supported"))


def test_filter_part_calls_and_confirmed_mcp_tools():
    web, mcp, builtin = [[{"function": {"name": name}} for name in names] for names in
                         (["web"], ["ok", "danger", "off"], ["ask", "todo"])]

    def hint(name):
        return {"danger": {"confirm": True}, "off": {"confirm": False}}.get(name)

    specs = same("part_offers", web, mcp, hint, builtin, {"ask"})
    assert specs == web + mcp[:1] + builtin[1:]
    calls = [SimpleNamespace(name=name) for name in ("danger", "ask", "ok", "web", "todo")]
    assert same("offered_calls", specs, calls) == calls[2:]
    same("part_offers", [], [], None, [], set())


def test_image_results_and_model_capabilities():
    same("result_images", ["a", "b"], "изображения")
    for models in (None, {}, [None, {"id": "m", "caps": {"name": "vision"}}],
                   [{"id": "m", "caps": ["vision", {"name": "vision"}]}]):
        same("model_vision", dict(models=models), "m")


def test_window_cache_revalidation_and_tool_cache_eviction():
    for rotating in (False, True):
        for sending in (False, True):
            for age in (-1, 0, 4, 5, 11, 60):
                for value in (None, {"m": 10}):
                    cache = {1: (50.0, value), 2: (0, {}), 3: (500, {})}
                    same("windows_cache", cache, 1, "m", 50.0 + age, 10.0, 60.0, rotating, sending)
    cache = {("a", "b"): 0, ("c", "d"): 11, ("e", "f"): 12}
    same("no_tools_cache", cache, ("g", "h"), 20.0, 10, 2)
    assert cache == {("e", "f"): 12, ("g", "h"): 20}
