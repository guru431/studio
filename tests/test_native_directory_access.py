"""Выбор источника LDAP и обязательный TLS перед передачей реквизитов."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_directory_uses_encrypted_settings_or_fails_closed():
    for module in reference, core:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE settings(key,value)")
            env = {"STUDIO_LDAP_URL": "ldaps://example.test", "STUDIO_LDAP_BIND_PASSWORD": "sample"}
            config, reenter = module.directory_config(conn, env, str, ValueError)
            assert config["enabled"] and not reenter
            assert "sample" not in repr(module.directory_view(config, False))
            for invalid in ("[]", "bad"):
                conn.execute("DELETE FROM settings")
                conn.execute("INSERT INTO settings VALUES ('ldap',?)", (invalid,))
                assert module.directory_config(conn, env, str, ValueError) == ({}, True)


def test_failed_starttls_prevents_bind():
    for module in reference, core:
        calls = []
        conn = SimpleNamespace(open=lambda **k: calls.append("open"),
                               start_tls=lambda **k: calls.append("start_tls"),
                               bind=lambda **k: calls.append("bind") or True)
        assert not module.directory_bind(conn, False)
        assert calls == ["open", "start_tls"]
        assert module.directory_bind(conn, True)
        assert calls[2:] == ["open", "bind"]
