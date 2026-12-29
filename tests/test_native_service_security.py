"""Контракты записи пароля, чтения состояния сайта и выдачи ключей."""
import base64
import hmac
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_service_password_record_matches_existing_encoding():
    def derive(password, salt, n, r, p):
        assert (n, r, p) == (32768, 8, 1)
        assert password == "example" and salt == b"salt"
        return b"result"

    for module in reference, core:
        value = module.service_password_record("example", (32768, 8, 1), b"salt", derive)
        assert value == "scrypt$32768$8$1$c2FsdA==$cmVzdWx0"
        assert not module.service_password_upgrade(value, 32768)
        assert module.service_password_matches("example", value, derive, hmac.compare_digest, base64.b64decode)
        for malformed in ("", "other$0$0$0$$", value + "$", value.replace("32768", "invalid")):
            assert not module.service_password_matches("example", malformed, pytest.fail, pytest.fail, base64.b64decode)


def test_service_https_message_and_status(tmp_path):
    payload = {"origin": "https://example.test", "domain": "пример"}
    assert core.service_https_message(payload) == reference.service_https_message(payload)
    status = tmp_path / "status.json"
    for content, expected in ((b"[]", {}), (b"{", {}), (reference.service_https_message(payload), payload)):
        status.write_bytes(content)
        for module in reference, core:
            assert module.service_https_status(True, tmp_path) == expected
            assert module.service_https_status(False, tmp_path) == {}


def test_derivation_key_is_not_silently_replaced():
    db = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: (b"example",)))
    config = SimpleNamespace(data_key="other")

    def unavailable(value):
        raise ValueError

    for module in reference, core:
        with pytest.raises(ValueError):
            module.service_identifier_seed(db, "seed", unavailable, config)
