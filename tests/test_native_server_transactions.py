"""Переходы между подсистемами и откаты на независимых копиях одной схемы."""
from contextlib import closing
from contextvars import ContextVar
from hmac import compare_digest
from types import SimpleNamespace
import sqlite3
from weakref import WeakValueDictionary

import pytest

import db
from studio_native import core, reference


@pytest.fixture(params=[reference] if core is reference else [reference, core])
def engine(request):
    return request.param


@pytest.fixture
def database(schema_db):
    with closing(db.connect(":memory:")) as conn:
        conn.deserialize(schema_db)
        conn.execute("INSERT INTO users(id, login, name, pw_hash, created, email)"
                     " VALUES (7, 'owner', 'Owner', 'hash', 1, 'user@example.test')")
        yield conn


def test_transaction_requiring_own_commit_rejects_an_outer_writer(engine, database):
    transaction = engine.WriteTransaction(database, True)
    with transaction:
        database.execute("UPDATE users SET name='New' WHERE id=7")
        with pytest.raises(RuntimeError):
            with transaction:
                pytest.fail("Re-entering the same context could commit its outer write")
        with pytest.raises(sqlite3.OperationalError):
            with engine.WriteTransaction(database, False, nested=False):
                pytest.fail("A post-commit action would run before the outer commit")
        assert database.in_transaction
    assert database.execute("SELECT name FROM users WHERE id=7").fetchone()[0] == "New"


def test_context_restore_and_cleanup_invalidate_only_previous_generations(engine, database):
    registry = WeakValueDictionary()
    current = ContextVar("current", default=None)
    original = engine.creation_capture(registry, database, 7, None)
    with engine.CreationBinding(current, original):
        assert engine.creation_capture(registry, database, 7, current.get()) is original
        assert engine.creation_check(registry, database, 7, current.get(), False) is None
        with engine.creation_epoch(registry, database, 7):
            blocked = engine.creation_capture(registry, database, 7, None)
            assert engine.creation_check(registry, database, 7, None, False) == "history_changed"
        with pytest.raises(ValueError):
            with engine.CreationBinding(current, blocked):
                assert engine.creation_check(registry, database, 7, current.get(), False) == "history_changed"
                raise ValueError
        assert current.get() is original
        assert engine.creation_check(registry, database, 7, current.get(), False) == "history_changed"
    assert current.get() is None
    assert engine.creation_check(registry, database, 7, None, False) is None
    database.execute("UPDATE users SET disabled=1 WHERE id=7")
    assert engine.creation_check(registry, database, 7, None, False) == "login"
    assert engine.creation_check(registry, database, 7, None, True) is None


def test_login_uses_current_password_and_keeps_unrelated_ip_reservations(engine, database):
    def reserve():
        return engine.login_prepare(database, "owner", [("pair", "owner", "ip"), ("ip", "ip")],
                                    True, repr, lambda: 10)

    original, row = reserve()
    database.execute("UPDATE users SET pw_hash='replacement' WHERE id=7")
    assert engine.login_success(database, row, "rehash", repr, "owner", "ip", original) is None
    current, row = reserve()
    assert engine.login_success(database, row, "rehash", repr, "owner", "ip", current) == 7
    assert database.execute("SELECT pw_hash FROM users WHERE id=7").fetchone()[0] == "rehash"
    assert [r[0] for r in database.execute("SELECT id FROM auth_attempts")] == [original[("ip", "ip")]]


def test_link_and_legacy_default_rollback_together(engine, database):
    legacy = ("chat", "photo", "video")
    body = SimpleNamespace(kind="openai", cleaner=False, s06=False, via_cleaner=False, local_models=False)

    def attach(uid, cid, sections):
        for section in sections:
            assert engine.provider_link(database, uid, section, cid, lambda: 10, legacy)
            engine.provider_models(database, uid, section, cid, ["m"], legacy)
        row = database.execute("SELECT default_connection_id, default_model FROM users WHERE id=7").fetchone()
        assert tuple(row) == (cid, "m")
        raise ValueError("cancel")

    with pytest.raises(ValueError, match="cancel"):
        with engine.WriteTransaction(database, False):
            engine.provider_insert(database, 7, body, ("test", "https://example.test", b"stored", False),
                                   9, ["chat"], attach)
    for table in ("connections", "section_links", "section_defaults"):
        assert not database.execute(f"SELECT 1 FROM {table}").fetchall()
    assert database.execute("SELECT default_model FROM users WHERE id=7").fetchone()[0] is None


def test_failed_signing_does_not_consume_code_or_leave_a_token(engine, database):
    engine.session_start(database, 7, "session", "csrf", 10, 90, None)
    flow = SimpleNamespace(challenge="expected", nonce="nonce")
    engine.oidc_store_code(database, "code", "session", "binding", flow, 11, 30)

    def owner(challenge="expected"):
        return engine.oidc_code_owner(database, "code", "binding", 12, challenge, compare_digest, lambda *_: False)

    with pytest.raises(ValueError, match="signing"):
        with engine.WriteTransaction(database, True, nested=False):
            assert owner("wrong") is None
            row, source = owner()
            age = engine.oidc_store_access(database, "access", row["session_digest"], "binding", source, 12, 3600)
            assert age == 88 and owner() is None
            raise ValueError("signing")
    assert not database.execute("SELECT 1 FROM cleaner_oidc_tokens").fetchall()
    assert owner()[0]["nonce"] == "nonce"
    assert owner() is None


def test_push_and_stream_recheck_revocation(engine, database):
    engine.session_start(database, 7, "device", "csrf", 10, 100, None)
    engine.notify_subscribe(database, 7, "device", "https://example.test/push", ("public", "auth"), 11, "ru")
    rows = engine.notify_subscribers(database, 7, 12, set())
    assert len(rows) == 1
    assert engine.notify_subscribers(database, 7, 12, {"device"}) == []
    database.execute("UPDATE users SET disabled=1 WHERE id=7")
    assert engine.notify_payload(database, rows[0], lambda: 13, ("Studio", "Ready"), "ru", "chat", "done") is None
    assert engine.session_load(database, "device", lambda: 13, True, (10, 5, 90), tuple) is None
    assert not database.execute("SELECT 1 FROM sessions").fetchall()


def test_recovery_and_mfa_changes_roll_back_with_audit_error(engine, database):
    engine.session_start(database, 7, "one", "csrf", 0, 100, None)
    engine.session_start(database, 7, "two", "csrf", 1, 100, None)
    database.execute("INSERT INTO email_tokens(digest,kind,user_id,email,password_stamp,created,expires)"
                     " VALUES ('token','reset',7,'user@example.test','stamp',1,99)")
    row = database.execute("SELECT * FROM email_tokens").fetchone()
    with pytest.raises(RuntimeError, match="journal"):
        with engine.WriteTransaction(database, True):
            assert sorted(engine.mail_recover(database, row, 2, "changed")) == ["one", "two"]
            engine.authenticator_enable(database, 7, b"encrypted", 10, ["first", "second"])
            raise RuntimeError("journal")
    assert tuple(database.execute("SELECT pw_hash, totp_secret FROM users WHERE id=7").fetchone()) == ("hash", None)
    assert database.execute("SELECT count(*) FROM sessions").fetchone()[0] == 2
    assert not database.execute("SELECT 1 FROM totp_backup").fetchall()
    assert engine.mail_recover(database, row, 99, "expired") is None
    assert sorted(engine.mail_recover(database, row, 2, "changed")) == ["one", "two"]
    assert engine.mail_recover(database, row, 2, "again") is None


def test_archive_pages_resume_on_ties_without_crossing_owners(engine, database):
    database.execute("CREATE TABLE sample(id TEXT, user_id INTEGER, created REAL, deleted REAL)")
    gallery = "SELECT * FROM sample WHERE deleted IS NULL"

    def read(owner, source="sample", live=" AND deleted IS NULL"):
        pages = engine.ArchivePages(database, owner, source, live, 2)
        return [[row["id"] for row in page] for page in pages]

    assert read(7) == [[]]
    assert read(7, gallery, None) == []
    database.executemany("INSERT INTO sample VALUES (?, ?, ?, ?)", [
        ("b", 7, 1, None), ("a", 7, 1, None), ("c", 7, 1, None), ("d", 7, 1, 2),
        ("other", 8, 1, None), ("e", 7, 2, None),
    ])
    assert read(7) == read(7, gallery, None) == [["a", "b"], ["c", "e"]]
    assert read(8) == [["other"]]


def test_frozen_localization_tables_and_malformed_source(engine):
    script = ('Object.freeze({"Путь {}":"Path {}","Дальше":"Next"});'
              'Object.freeze(["Путь {}"]); Object.freeze(["Путь {}"]);')
    catalog = engine.EnglishCatalog.from_source(script)
    assert catalog.message("Путь Дальше") == "Path Дальше"
    assert catalog.message("Дальше") == "Next"
    with pytest.raises(ValueError, match="StudioEnglish"):
        engine.EnglishCatalog.from_source(script.split(";")[0])


def test_slow_mail_cannot_overwrite_a_new_invitation_or_undo_revocation(engine, database):
    body = SimpleNamespace(email="invited@example.test", comment="group", is_admin=False)

    def prepare(now):
        return engine.invite_prepare(database, body, 7, lambda: "token", lambda: now, lambda n: "a" * (2*n), 30)[1]

    first = prepare(10)
    later = prepare(11)
    assert engine.invite_publish(database, body, 7, later, "second", False, 30)["token_hash"] == "second"
    assert engine.invite_publish(database, body, 7, first, "first", False, 30) is None
    resend = prepare(12)
    assert engine.invite_revoke(database, first[0], 13)
    assert engine.invite_publish(database, body, 7, resend, "third", False, 30) is None
    assert tuple(database.execute("SELECT token_hash, revoked FROM invitations").fetchone()) == (None, 13)


def test_access_change_rejects_missing_groups_before_removing_the_old_rules(engine, database):
    def bad(*args):
        return ValueError(*args)

    with engine.WriteTransaction(database, True):
        group = engine.access_save_group(database, None, "Редакторы", lambda: 10, bad)["id"]
        row = database.execute("INSERT INTO mcp_servers(user_id,name,url,secret_enc)"
                               " VALUES(NULL,'mcp','https://example.test',X'00')")
        sid = row.lastrowid
        engine.access_set_tools(database, sid, {"read": [group, group], "list": []}, bad)
        with pytest.raises(ValueError, match="group"):
            engine.access_set_tools(database, sid, {"write": [group], "read": [-1]}, bad)
        with pytest.raises(ValueError, match="taken"):
            engine.access_save_group(database, None, "РЕДАКТОРЫ", lambda: 11, bad)
    rules = database.execute("SELECT r.tool, g.group_id FROM access_rules r LEFT JOIN access_rule_groups g"
                             " ON g.rule_id=r.id WHERE r.item_id=? ORDER BY r.tool", (sid,))
    assert list(map(tuple, rules)) == [("list", None), ("read", group)]
