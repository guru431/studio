"""Выбор допустимых маршрутов и отчёт пробного запроса."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_restricted_model_rejected_before_probe():
    for module in reference, core:
        conn = SimpleNamespace(kind="openai", cleaner=False, proxied=True)
        args = conn, "model", lambda _: False, lambda *a: True, pytest.fail, pytest.fail
        with pytest.raises(ValueError) as err:
            module.provider_probe_gate(*args)
        assert err.value.args[0] == "srvllm"
        assert not module.provider_probe_gate(conn, "model", lambda _: True, pytest.fail, pytest.fail, pytest.fail)


def test_refusals_do_not_read_private_bodies():
    for module in reference, core:
        result = module.provider_probe_refusal(SimpleNamespace(status_code=401), {401: "bad"}, pytest.fail)
        assert result.endswith("bad")


def test_stale_snapshot_cannot_publish_probe():
    for module in reference, core:
        def report(conn, snap, source, fields):
            assert source == "server" and fields == {"model": {"at": 15, "source": "server"}}
            return fields

        assert module.provider_record_probe(None, (), "model", {}, lambda: 15, report, lambda *a: False) is None
