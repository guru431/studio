"""Сверка структуры токена и раннего отказа до операции с БД."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_public_fields_and_claims_match():
    numbers = SimpleNamespace(n=2 ** 512 + 17, e=65537)
    cfg = SimpleNamespace(issuer="https://example.test")
    source = {"subject": "subject", "login": "тест"}
    assert core.cleaner_jwks(numbers, "key") == reference.cleaner_jwks(numbers, "key")
    args = cfg, source, "nonce", "access", 1700000000, ("key", "client", 60)
    assert core.cleaner_signing_input(*args) == reference.cleaner_signing_input(*args)


def test_invalid_ticket_does_not_consume_grant():
    for module in reference, core:
        for body, issue in ((None, "invalid_token"), (b"{", "invalid_request"), (b"{}", "invalid_token")):
            assert module.cleaner_redeem_ticket(None, None, body, "sw1_", True, 60, (None,) * 5) == (issue, None)
