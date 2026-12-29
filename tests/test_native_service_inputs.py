"""Сверка конфигурации, статуса SMTP и версий шаблонов."""
from contextlib import closing
from pathlib import Path
from string import Formatter
from urllib.parse import urlsplit

import pytest

import account_mail
import config
import db
import prompt_catalog
import site_https
from studio_native import core


def test_environment_and_oidc_reject_partial_settings_without_values(golden):
    env = {"STUDIO_DATA_KEY": "test-key", "STUDIO_DB": "data.db", "STUDIO_MEDIA_DIR": "media",
           "STUDIO_ORIGIN": "https://studio.example.test/", "STUDIO_MANAGED_HTTPS": "1",
           "STUDIO_SPARK_CHAT_URL": " https://spark.example.test/// ", "STUDIO_CLEANER_CA": "ca.pem"}
    oidc = dict(zip(config.OIDC_ENV, ("https://cleaner.example.test/login/studio/callback", "v" * 43, "pem")))
    args = env, config.REQUIRED, lambda value: None, Path, ""
    fields = core.service_config_fields(*args)
    golden.check("service_config_fields", fields)
    assert fields["managed_https"] and fields["cleaner_ca"] == Path("ca.pem")
    with pytest.raises(RuntimeError) as missing:
        core.service_config_fields({"STUDIO_DATA_KEY": "test-key"}, *args[1:])
    assert "test-key" not in str(missing.value) and "STUDIO_DB" in str(missing.value)
    values = config.OIDC_ENV, env["STUDIO_ORIGIN"], urlsplit
    assert core.service_oidc_fields(env, *values) is None
    assert core.service_oidc_fields(oidc, *values) == ("https://studio.example.test", *oidc.values())
    for target in ("https://example.test:0/login/studio/callback", "https://example.test:65536/login/studio/callback",
                   "https://example.test/login/studio/callback?bad", "https://[bad]/login/studio/callback"):
        with pytest.raises(RuntimeError) as invalid:
            core.service_oidc_fields({**oidc, config.OIDC_ENV[0]: target}, *values)
        assert "v" * 43 not in str(invalid.value)


def test_mail_status_belongs_to_the_settings_used_for_delivery(schema_db):
    env = {"STUDIO_SMTP_TLS": "ssl", "STUDIO_SMTP_PORT": "bad"}
    assert core.smtp_env_fields(env, "starttls")["port"] == 465
    body = account_mail.Settings(host=" smtp.example.test ", sender="demo@example.test", port=587,
                                 admin_password="omit", password="sample")
    saved = core.smtp_prepare_settings(body)
    assert "admin_password" not in saved and saved["host"] == "smtp.example.test"
    with closing(db.connect(":memory:")) as conn:
        conn.deserialize(schema_db)
        assert core.smtp_save_settings(conn, saved, {}, lambda _: b"sealed")
        core.smtp_record_delivery(conn, saved, "ok", lambda: saved, lambda: 10)
        core.smtp_record_delivery(conn, saved, "mail", lambda: {}, None)
        assert core.smtp_delivery_status(conn, saved, account_mail.configured) == {
            "configured": True, "last": {"at": 10, "code": "ok"}}
        changed = dict(saved, port=465, password=None)
        assert not core.smtp_save_settings(conn, changed, saved, None)
        changed["password"] = ""
        assert core.smtp_save_settings(conn, changed, saved, lambda _: b"rotated")
        assert core.smtp_delivery_status(conn, changed, account_mail.configured)["last"] is None


def test_https_payload_excludes_confirmation_password():
    for payload in ({"action": "clear"}, {"domain": "example.test", "certificate": "data", "key": "opaque", "chain": ""}):
        raw = core.json_bytes(dict(payload, password="confirmation"))
        assert core.https_admin_submission(raw, site_https.Clear, site_https.Upload) == ("confirmation", payload)


def test_prompt_revisions_publish_atomically_and_never_overwrite_history(tmp_path):
    rules = prompt_catalog.RULES
    name = "translate_text"
    root = tmp_path / core.__name__.rsplit(".", 1)[-1]
    root.mkdir()

    def directory():
        return root

    assert core.prompt_read(name, None, rules, directory) is None
    content = core.json_bytes("Переведи на {lang}", ensure_ascii=False)
    core.prompt_publish(root, name, "00000001", content, "one", rules)
    with pytest.raises(FileExistsError):
        core.prompt_publish(root, name, "00000001", b"null", "same", rules)
    assert core.prompt_render(name, {"lang": "en"}, rules, directory, Formatter().parse) == "Переведи на en"
    core.prompt_publish(root, name, "00000002", b"null", "two", rules)
    assert core.prompt_read(name, "00000001", rules, directory) == "Переведи на {lang}"
    assert core.prompt_render(name, {}, rules, directory, Formatter().parse) is None
    (root / f"{name}.0000000x.json").write_bytes(content)
    files = core.prompt_version_files(name, rules, directory)
    assert [p.name for p in files] == [f"{name}.00000001.json", f"{name}.00000002.json"]
    assert not list(root.glob("tmp*"))
    current = root / f"{name}.current.json"
    current.write_bytes(b" " * 100001)
    with pytest.raises(ValueError):
        core.prompt_read(name, None, rules, directory)
