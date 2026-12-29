"""Выбор источника LDAP и обязательный TLS перед передачей реквизитов."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

from studio_native import core


def test_directory_uses_encrypted_settings_or_fails_closed():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE settings(key,value)")
        env = {"STUDIO_LDAP_URL": "ldaps://example.test", "STUDIO_LDAP_BIND_PASSWORD": "sample"}
        config, reenter = core.directory_config(conn, env, str, ValueError)
        assert config["enabled"] and not reenter
        assert "sample" not in repr(core.directory_view(config, False))
        for invalid in ("[]", "bad"):
            conn.execute("DELETE FROM settings")
            conn.execute("INSERT INTO settings VALUES ('ldap',?)", (invalid,))
            assert core.directory_config(conn, env, str, ValueError) == ({}, True)


def test_failed_starttls_prevents_bind():
    calls = []
    conn = SimpleNamespace(open=lambda **k: calls.append("open"),
                           start_tls=lambda **k: calls.append("start_tls"),
                           bind=lambda **k: calls.append("bind") or True)
    assert not core.directory_bind(conn, False)
    assert calls == ["open", "start_tls"]
    assert core.directory_bind(conn, True)
    assert calls[2:] == ["open", "bind"]
