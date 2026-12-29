from types import SimpleNamespace

from studio_native import core


def test_probe_routes_and_error_messages(golden):
    for ms in (-1, 0, 0.0005, 0.0015, 0.1255):
        golden(core.probe_millis, 0., ms)
    for slot in (None, "/slot/models"):
        golden(core.probe_urls, "https://example.org/models", slot, True)
    for timeout, connect in ((True, False), (False, True), (False, False)):
        golden(core.probe_down, timeout, connect, "HTTPError", 60)
    for words in (None, "", "отказ"):
        a = golden(core.probe_route, "/models", 1, 200, {"ok": True}, None)
        core.probe_layers(a, words)
        golden.check("probe_layers", a)
    golden(core.probe_route, "/models", None, None, None, "нет сети")
    for code in (200, 400, 401):
        golden(core.probe_result, code, 120, "тест🙂ошибка", 5)
        golden(core.probe_refused, code, {401: "нет"}, "причина")
    for name in (None, "temperature", "reasoning", "seed"):
        golden(core.profile_refusal, name, {"temperature": 0.1}, ("reasoning",), ("effort", "model {0}", "profile {}"))


def test_discovery_keeps_empty_and_missing_lists_distinct(golden):
    for models in (None, [], [{"id": "m"}]):
        ids = golden(core.probe_model_ids, models)
        golden(core.probe_discovery, ["photo", "video", "chat"], True, ids, ["m2"])
    obj = SimpleNamespace(model_dump=lambda **kw: kw)
    assert core.browser_check([obj], [obj]) == ([{'exclude_none': True}], [{}])
    assert core.browser_check(None, None) == ([], [])
