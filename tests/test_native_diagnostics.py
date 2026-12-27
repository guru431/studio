from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args), (name, args)
    return result


def test_probe_routes_and_error_messages():
    for ms in (-1, 0, 0.0005, 0.0015, 0.1255):
        same("probe_millis", 0., ms)
    for slot in (None, "/slot/models"):
        same("probe_urls", "https://example.org/models", slot, True)
    for timeout, connect in ((True, False), (False, True), (False, False)):
        same("probe_down", timeout, connect, "HTTPError", 60)
    for words in (None, "", "отказ"):
        a = same("probe_route", "/models", 1, 200, {"ok": True}, None)
        b = a.copy()
        core.probe_layers(a, words)
        reference.probe_layers(b, words)
        assert a == b
    same("probe_route", "/models", None, None, None, "нет сети")
    for code in (200, 400, 401):
        same("probe_result", code, 120, "тест🙂ошибка", 5)
        same("probe_refused", code, {401: "нет"}, "причина")
    for name in (None, "temperature", "reasoning", "seed"):
        same("profile_refusal", name, {"temperature": 0.1}, ("reasoning",), ("effort", "model {0}", "profile {}"))


def test_discovery_keeps_empty_and_missing_lists_distinct():
    for models in (None, [], [{"id": "m"}]):
        ids = same("probe_model_ids", models)
        same("probe_discovery", ["photo", "video", "chat"], True, ids, ["m2"])
    obj = SimpleNamespace(model_dump=lambda **kw: kw)
    same("browser_check", [obj], [obj])
    same("browser_check", None, None)
