"""Сверка подготовки доставки и фильтрации ошибок."""
from urllib.parse import urlsplit

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_push_fields_and_headers_agree():
    def run(module):
        claims = module.push_signing_input(urlsplit("https://push.example.test/device/1"), 100.5, 720, "https://example.test")
        authorization = module.push_authorization(claims, 123, 456, "public")
        row = dict(endpoint="https://push.example.test/device/1", p256dh="QQ", auth="Qg")
        return module.push_request(row, b"C", 60, lambda _: authorization, lambda *args: b"".join(args))
    assert run(core) == run(reference)


def test_ntfy_errors_and_optional_credentials():
    for module in reference, core:
        failure = ValueError("private")
        assert module.notification_failures([None, failure], False) == [(1, "ValueError")]
        with pytest.raises(ValueError) as raised:
            module.notification_failures([failure], True)
        assert raised.value is failure
        row = dict(token_enc=None, lang="en", topic="demo", server="https://ntfy.example.test")
        url, headers, fields = module.ntfy_request(row, "title", {"en": "body", "ru": "текст"}, "https://example.test/",
                                                   "chat/2", "ru", lambda _: pytest.fail())
        assert not headers and url == row["server"] + "/"
        assert fields["click"] == "https://example.test/#/chat/2" and fields["message"] == "body"
