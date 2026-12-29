"""Сверка обработки потока, лимитов, инструментов и кэшей чата."""
from types import SimpleNamespace

from studio_native import core


def test_thought_segments_hidden_pulses_loop_and_local_cut(golden):
    limits = SimpleNamespace(STRAY_MAX=6, THINK_EVERY_SEC=2, REASONING_MAX=6, REASONING_CUT="…")

    def local(conn, model):
        return conn == model

    for enabled in (False, None, True):
        for conn in (None, "api", "local"):
            task = SimpleNamespace(stray=0, thought=-float("inf"), think_from=None, reasoning="", reasoning_cut=False,
                                   thinking=enabled, conn=conn, model="local")
            golden(core.thought_fragment, task, "а😀", 0.0, limits, local, track=True)
            golden(core.thought_fragment, task, "b", 1.0, limits, local, track=True)
            task.think_from = None
            golden(core.thought_fragment, task, "вг", 2.0, limits, local, track=True)
            golden(core.thought_fragment, task, "дё", 2.1, limits, local, track=True)


def test_usage_in_several_chunks_ignores_invalid_numbers(golden):
    params, usage = {}, {}
    golden(core.stream_usage, {"applied_parameters": {"min_p": True, "temperature": 0.4}}, params, usage, track=True)
    golden(core.stream_usage, {"usage": {"prompt_tokens": 2**80}, "applied_parameters": {}}, params, usage, track=True)
    golden(core.stream_usage, {"usage": {"completion_tokens": 7, "prompt_tokens": False}}, None, usage, track=True)
    assert params == {"temperature": 0.4} and usage == {"in": 2**80, "out": 7}
    prior = {"out": 100}
    golden(core.accumulate_usage, prior, usage, track=True)
    assert prior == {"in": 2**80, "out": 107}
    golden(core.chat_done, "done", 0.0, {"usage": prior, "total_ms": 8}, track=True)
    golden(core.chat_done, "stopped", None, None, track=True)


def test_complete_mcp_calls_clean_strings_and_check_indices(golden):
    for tools in [None, "broken", [0, dict(id="x\ud800", function=dict(name="a", arguments="{}\udc00"))],
                  [None] * 64 + [{}], [dict(id="x" * 257)]]:
        calls = core.ToolCalls()
        ok = core.reply_calls(calls, dict(tool_calls=tools))
        golden.check("tool_calls", (ok, calls.finish()))


def test_round_budget_with_images_retry_and_refusals(golden):
    specs = [dict(function=dict(name="search"))]
    messages = [dict(role="system", content="A"), dict(role="user", content=[dict(type="image_url", media_id="1")])]
    params = dict(max_completion_tokens=24, max_tokens=8, top_p=0.1)
    for mcp in (None, (2, 0, 3.0, 48), (5000, 9, 3.0, 48)):
        for thinking in (None, True, False):
            golden(core.round_payload, params, "🌞", messages, specs, thinking, mcp, track=True)
    golden(core.round_payload, {}, "test", [], [], None, None, track=True)
    golden(core.compact_budget, messages, specs, params, 3.0, 512, 16, 0.92, track=True)
    for message in ("Tool_choice requires", "Doesn't support Function calling", "UNKNOWN", "tools\nnot enabled",
                    "Not supported: tools", "другая ошибка"):
        for builtin in (False, True):
            golden(core.tool_refusal, message, builtin, ("unknown", "not supported"), track=True)


def test_filter_part_calls_and_confirmed_mcp_tools(golden):
    web, mcp, builtin = [[{"function": {"name": name}} for name in names] for names in
                         (["web"], ["ok", "danger", "off"], ["ask", "todo"])]

    def hint(name):
        return {"danger": {"confirm": True}, "off": {"confirm": False}}.get(name)

    specs = golden(core.part_offers, web, mcp, hint, builtin, {"ask"}, track=True)
    assert specs == web + mcp[:1] + builtin[1:]
    calls = [SimpleNamespace(name=name) for name in ("danger", "ask", "ok", "web", "todo")]
    assert golden(core.offered_calls, specs, calls, track=True) == calls[2:]
    golden(core.part_offers, [], [], None, [], set(), track=True)


def test_image_results_and_model_capabilities(golden):
    golden(core.result_images, ["a", "b"], "изображения", track=True)
    for models in (None, {}, [None, {"id": "m", "caps": {"name": "vision"}}],
                   [{"id": "m", "caps": ["vision", {"name": "vision"}]}]):
        golden(core.model_vision, dict(models=models), "m", track=True)


def test_window_cache_revalidation_and_tool_cache_eviction(golden):
    for rotating in (False, True):
        for sending in (False, True):
            for age in (-1, 0, 4, 5, 11, 60):
                for value in (None, {"m": 10}):
                    cache = {1: (50.0, value), 2: (0, {}), 3: (500, {})}
                    golden(core.windows_cache, cache, 1, "m", 50.0 + age, 10.0, 60.0, rotating, sending, track=True)
    cache = {("a", "b"): 0, ("c", "d"): 11, ("e", "f"): 12}
    golden(core.no_tools_cache, cache, ("g", "h"), 20.0, 10, 2, track=True)
    assert cache == {("e", "f"): 12, ("g", "h"): 20}
