"""Переходы между попытками запроса, отказами и продолжениями."""
from types import SimpleNamespace as Record

from studio_native import core


def test_cycle_retries_release_once_and_keep_history(golden):
    import chat_limits as limits

    def run(api):
        task = Record(conn=Record(kind="srvllm"), model="model", freed=False, forced=False,
                      rounds=0, parts=0, ratio=3., resume=None, limit=4000, builtin_off=False,
                      _answer_limit_too_big=lambda: False, messages=[{"role": "user", "content": "x"}],
                      thinking=True, _request=lambda offer: [], mcp_model_sid=None, params={})
        local = lambda *_: True
        rounds = api.TurnRounds(2)
        for resume in (None, {}, {"history_end": 3, "compacted": True}):
            task.resume = resume
            api.round_history(task)
            yield task.history_end, task.forced
        task.resume = None
        for ending in (limits.TOOLS_REFUSED, limits.BUSY, limits.BUSY, limits.TOO_LONG,
                       "length", "length", "length", limits.TOO_LONG, "stop"):
            specs, first, builtin = rounds.offer(task, [], [] if task.builtin_off else [{"a": "x"}])
            yield specs, first, builtin, task.spec_size
            yield api.round_request(task, specs, "m", local, bool(rounds.retries), None)
            yield rounds.accept(task, ending, limits, local), task.freed, rounds.retries, task.forced
        assert not api.round_free_images(task, local)  # часть повторно не освобождает модели того же хода
        task.conn = None
        task.mcp_model_sid = 1
        for limit in (None, 0, 100):
            task.limit = limit
            yield api.round_request(task, [], "m", local, False, 50)
        for names in (["run_part"], ["run_part", "a"], ["b"], ["other"]):
            calls = [Record(name=name) for name in names]
            specs, *_ = rounds.offer(task, [{"name": "a"}], [])
            for ending in (None, "length", "tool_calls"):
                before = api.round_tools(task, bool(specs), calls, ending)
                if before is not None:
                    task.parts += "run_part" in names
                    api.round_count(task, calls, before)
                yield before, task.rounds

    golden.check("run", list(run(core)))


def test_round_refusals_do_not_enable_fallback_calls_through_cleaner(golden):
    import chat_limits as limits
    import profiles

    def run(api):
        task = Record(params={"reasoning_effort": "low", "max_tokens": 1}, sampling={"top_p": .5},
                      conn=Record(routed=False, cleaner=False), mcp=None, model="m")
        for text in ("maximum context length", "unsupported reasoning_effort", "unknown top_p",
                     "unknown tools", "unknown max_tokens", "other"):
            for builtin in (False, True):
                yield api.round_refusal(task, text, True, builtin, profiles, limits)
        for routed in (True, False):
            task.conn.routed = routed
            for ending in ("stop", None, "length"):
                yield api.round_text_calls(task, "x <tool_call>", ending, lambda *_: True)
        cache = {}
        for ident, endpoint in ((1, ("old",)), (2, ("b",)), (1, ("new",)), (2, ("b",)), (3, ("c",))):
            yield api.usage_payload({"x": 1}, cache, ident, endpoint)
            api.refused_usage(cache, ident, endpoint, 2)
            yield list(cache.items())

    result = list(run(core))
    for index, (kind, message, marker) in enumerate(result[:12]):
        if kind in ("length", "builtin"):
            assert marker is (limits.TOO_LONG if kind == "length" else limits.TOOLS_REFUSED)
            result[index] = (kind, message, None)
    golden.check("refusals", result)


def test_summary_batches_character_boundaries_and_single_echo_retry(golden):
    import chat_limits as limits

    first = "🙂\n\nassistant: да"

    def run(api):
        for ending in ("stop", limits.BUSY, None, "length"):
            batches = api.SummaryBatches(first + first + "x", len(first), "длинный результат", 12)
            for reply in ("да", "итог 1", "да"):
                yield batches.next(limits)
                if result := batches.accept(None, ending, reply, limits):
                    yield result
                    break
        batches = api.SummaryBatches("🙂абвг", 2, "", 3)
        while item := batches.next(limits):
            yield item
            assert batches.accept(None, "length", "abcde", limits) is None
        yield batches.summary

    golden.check("run", list(run(core)))
