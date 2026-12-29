"""Согласованность решения о выдаче токена, выборе модели и видимости каталога."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_restricted_provider_never_reads_browser_token():
    for module in reference, core:
        conn = SimpleNamespace(shared=False, proxied=False, server_only=False, kind="openai", s06=False,
                               base_url="https://example.test")
        seen = []

        def read(provider):
            seen.append(provider)
            return "example"

        for field in ("shared", "proxied", "server_only", "s06", "kind"):
            old = getattr(conn, field)
            setattr(conn, field, "srvllm" if field == "kind" else True)
            assert module.provider_direct_token(conn, bool, read, (str, str)) is None
            setattr(conn, field, old)
        assert module.provider_direct_token(conn, lambda _: False, read, (str, str)) is None
        assert not seen
        assert module.provider_direct_token(conn, bool, read, (str, str))["token"] == "example"
        assert seen == [conn]


def test_catalog_sibling_slots_and_shared_defaults():
    def run(module):
        conn = SimpleNamespace(kind="srvllm", s06=True, id=1, proxied=True)
        options = {"photo": {"a": {}, "c": {}}, "video": {"b": {}, "c": {}}}

        def read(conn, section):
            return options[section]

        assert module.provider_catalog(conn, "chat", read) is None
        result = module.provider_discovered(conn, "photo", ["a", "b", "c"], read, lambda *args: args[-1])
        assert result == ["a", "c"]
        rows = [("chat", ["a"], (conn, "a")), ("video", [], None)]
        names = {"chat": "Chat", "video": "Video"}
        return module.provider_summary(1, rows, False, names, lambda *args: args[-2:], ["chat"], lambda: True)

    assert run(core) == run(reference)
