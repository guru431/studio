"""Сверка подготовки доставки и фильтрации ошибок."""
from base64 import urlsafe_b64decode, urlsafe_b64encode
from urllib.parse import urlsplit

import pytest

from studio_native import core


def test_push_fields_and_headers_agree(golden):
    endpoint = "https://push.example.test/device/1"
    claims = core.push_signing_input(urlsplit(endpoint), 100.5, 720, "https://example.test")
    authorization = core.push_authorization(claims, 123, 456, "public")
    row = dict(endpoint=endpoint, p256dh="QQ", auth="Qg")
    url, headers, body = core.push_request(row, b"C", 60, lambda _: authorization, lambda *args: b"".join(args))
    field = headers.pop("Authorization")
    assert field.startswith("vapid t=") and field.endswith(", k=public")
    token = field.removeprefix("vapid t=").removesuffix(", k=public")
    parts = [urlsafe_b64decode(part + "=" * (-len(part) % 4)) for part in token.split(".")]
    assert token == ".".join(urlsafe_b64encode(part).decode("ascii").rstrip("=") for part in parts)
    header, payload, signature = parts
    golden.check("run", (url, headers, body, header.decode("ascii"), payload.decode("ascii"), signature))


def test_ntfy_errors_and_optional_credentials():
    failure = ValueError("private")
    assert core.notification_failures([None, failure], False) == [(1, "ValueError")]
    with pytest.raises(ValueError) as raised:
        core.notification_failures([failure], True)
    assert raised.value is failure
    row = dict(token_enc=None, lang="en", topic="demo", server="https://ntfy.example.test")
    url, headers, fields = core.ntfy_request(row, "title", {"en": "body", "ru": "текст"}, "https://example.test/",
                                               "chat/2", "ru", lambda _: pytest.fail())
    assert not headers and url == row["server"] + "/"
    assert fields["click"] == "https://example.test/#/chat/2" and fields["message"] == "body"
