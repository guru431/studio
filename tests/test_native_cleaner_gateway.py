"""Маршрут предпросмотра, доступ ручной очистки и скрытие закрытых ошибок."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_refused_auth_never_exposes_body():
    upstream = SimpleNamespace(message=lambda _: pytest.fail(), json_body=lambda _: pytest.fail())
    for module in reference, core:
        for code in (401, 403):
            response = SimpleNamespace(status_code=code, is_success=False)
            with pytest.raises(ValueError) as err:
                module.cleaner_client_result(response, None, "refused", True, upstream)
            assert err.value.args == ("refused", 409)
            with pytest.raises(ValueError) as err:
                module.cleaner_self_check(response, upstream, lambda _: ("client_role",), "role")
            assert err.value.args[0] == ("cleaner" if code == 401 else "cleaner_role")


def test_local_preview_bound_to_original_connection():
    preview = SimpleNamespace(conn=object(), snapshot=(1,), receipt="test", remote_id="a", route="local")
    for module in reference, core:
        assert module.cleaner_send_request(preview, lambda _: (2,)) is None
        assert module.cleaner_send_request(preview, lambda _: (1,)) == (
            "/chats/a/local-requests/send", {"receipt": "test"})
        assert module.cleaner_events_url(None, "a", {"item_id": "../x"}) is None


def test_manual_never_reuses_foreign_key():
    body = SimpleNamespace(base_url="https://example.test", key="")
    connections = SimpleNamespace(check_base_url=lambda kind, url: url, _check_cleaner=lambda *a: None,
                                  check_token=lambda key: "entered")
    current = {"base_url": "https://other.example.test"}
    for module in reference, core:
        result = module.cleaner_manual_settings(1, body, connections, str, lambda uid: current, lambda _: pytest.fail())
        assert result == (body.base_url, "entered", current)
