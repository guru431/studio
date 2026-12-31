"""Проверка копии базы (manage.verify_backup, `manage.py verify-backup`, панель `/api/admin/backup-check`;
спека 2026-10-21-studio-export-restore-check, раздел 6)."""
import base64
import dataclasses
import hashlib
import json
import logging
import shutil
import sqlite3
import sys
import threading
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
import httpx
from cryptography.fernet import Fernet

import admin
import clock
import config
import db
import manage
import push
import security
import state
from conftest import T0, make_user, signin


def test_encrypted_schema_columns_are_checked_and_rotated(base):
    registered = {(table, column) for _, _, fields in manage._ENCRYPTED_COLUMNS for table, column, *_ in fields}
    columns = base.execute("SELECT m.name,p.name FROM sqlite_master m, pragma_table_info(m.name) p"
                           " WHERE m.type='table' AND p.name GLOB '*_enc'")
    # Таблицы отката хранят прежнюю схему подключений, которыми работающая версия не пользуется.
    rollback = {("cleaner_rollback", "token_enc"), ("access_rollback", "token_enc")}
    assert {tuple(row) for row in columns} - rollback <= registered


def add_rows(conn, users=1, tokens=3, files=(("a.png", True), ("b.png", True), ("gone.png", False))):
    for n in range(users):
        conn.execute("INSERT INTO users(login, name, pw_hash, created) VALUES (?, ?, 'x', ?)",
                     (f"secret-login-{n}", "name", T0))
    uid = conn.execute("SELECT MIN(id) FROM users").fetchone()[0]
    for n in range(tokens):
        conn.execute("INSERT INTO connections(user_id, name, kind, base_url, token_enc, sections, created)"
                     " VALUES (?, ?, 'openai', 'https://x.test/v1', ?, '[]', ?)",
                     (uid, f"c{n}", security.encrypt(f"key-{n}"), T0))
    for n, (name, present) in enumerate(files):
        rel = f"u{uid}/2027/01/{name}"
        conn.execute("INSERT INTO media(id, user_id, rel_path, mime, size, has_thumb, download_name, created)"
                     " VALUES (?, ?, ?, 'image/png', 1, 0, 'x', ?)", (f"m{n}", uid, rel, T0))
        if present:
            full = state.CFG.media_dir / rel
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_bytes(b"x")


def test_admin_status_only_exposes_aggregate_operational_data(studio, monkeypatch):
    import media_workbench
    import security_log
    import studio_cli_api
    monkeypatch.setattr(studio_cli_api, "refusals", 0)

    make_user(studio, "owner", is_admin=True)
    user = make_user(studio, "another")
    security_log.record(user, "login_fail", detail="login", ip="192.0.2.3")
    security_log.record(user, "unlock_fail", detail="pin")
    state.DB.execute("INSERT INTO cleaner_deletions(id,user_id,remote_id,base_url,token_enc,queued)"
                     " VALUES ('one', ?, 'remote-private', 'https://example.org', X'01', ?)", (user, T0))
    manage._record_result(state.DB, "restore_rehearsal", {"ok": True, "at": T0})

    async def storage():
        return {"share": {"state": "ok", "path": "private-path"}, "pending": {"files": 0, "since": None},
                "check": {"ok": True, "skipped": False, "at": T0, "path": "private-path"}}

    async def worker():
        return {"ready": True, "versions": {"private": "private"}}

    monkeypatch.setattr(admin, "get_storage", storage)
    monkeypatch.setattr(media_workbench, "capabilities", worker)
    signin(studio, "another")
    assert studio.c.get("/api/admin/status").status_code == 403
    signin(studio, "owner")
    result = studio.c.get("/api/admin/status")
    assert result.status_code == 200 and result.json() == {
        "share": "ok", "media_worker": True, "media_pending": {"files": 0, "since": None},
        "studio_cli": {"buffered_bytes": 0, "refusals": 0},
        "cleaner_pending": {"total": 1, "oldest": T0}, "access_expiring": 0,
        "failures_hour": {"login": 1, "pin": 1, "ldap": 0},
        "backup_check": {"ok": True, "at": T0, "skipped": False}, "rehearsal": {"ok": True, "at": T0},
    }


@pytest.fixture(autouse=True)
def roomy_disk(monkeypatch):
    """Свободное место — подменой: ночью диск workstation бывал почти полон, и проверка честно отвечала «мало
    места» (13 красных 2026-10-29); тест нехватки места ставит свою подмену поверх."""
    monkeypatch.setattr(shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(10 ** 12, 0, 10 ** 12))


@pytest.mark.integration  # Несколько реальных копий, ротация на диске и проверка целостности SQLite.
def test_daily_and_pre_migration_backups_share_two_slots(env, monkeypatch, schema_db):
    cfg = config.load()
    monkeypatch.setattr(clock, "NOW", lambda: T0)
    cfg.db_path.write_bytes(schema_db)
    folder = cfg.media_dir / "backup"
    assert manage.backup() == 0
    (folder / "studio-20000101.db").write_bytes(b"old snapshot")
    with closing(db.connect(cfg.db_path)) as conn:
        conn.execute(f"PRAGMA user_version = {db.VERSION - 1}")
    assert manage.migration_backup(cfg) == 0
    old_snapshot, = (folder / "migrations").glob("schema-*.db")
    assert len(list(folder.rglob("*.db"))) == 2
    assert manage.migration_backup(cfg) == 0
    snapshot, = (folder / "migrations").glob("schema-*.db")
    assert snapshot != old_snapshot
    with closing(db.connect(cfg.db_path)) as conn:
        conn.execute(f"PRAGMA user_version = {db.VERSION}")
    monkeypatch.setattr(clock, "NOW", lambda: T0 + 86400)
    assert manage.backup() == 0
    assert len(list(folder.rglob("*.db"))) == 2
    with closing(sqlite3.connect(snapshot)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION - 1
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_required_backup_mount_does_not_fall_back_to_local_storage(env, monkeypatch, schema_db):
    env.db_path.write_bytes(schema_db)
    monkeypatch.setenv("STUDIO_BACKUP_MOUNT", "1")
    monkeypatch.setattr(manage.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout=""))
    assert manage.backup() == 1
    with closing(db.connect(env.db_path)) as conn:
        conn.execute(f"PRAGMA user_version = {db.VERSION - 1}")
    assert manage.main(["migration-backup"]) == 1
    assert not (env.media_dir / "backup").exists()


@pytest.fixture
def base(env, monkeypatch, schema_db):
    """Рабочая база с учёткой, тремя токенами и тремя файлами (одного на шаре нет)."""
    monkeypatch.setattr(state, "CFG", config.load())
    env.db_path.write_bytes(schema_db)
    with closing(db.connect(env.db_path)) as conn:
        yield conn


def backup_of(conn, env, monkeypatch):
    monkeypatch.setattr(clock, "NOW", lambda: 1_792_454_400.0)   # 2026-10-20 00:00 UTC
    assert manage.main(["backup"]) == 0
    return env.media_dir / "backup" / "studio-20261020.db"


def tmp_files(env):
    folder = state.CFG.tmp_dir
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_work_history_and_digests_survive_backup_and_key_rotation(base, env, monkeypatch):
    add_rows(base, tokens=0, files=())
    base.execute("INSERT INTO work_items(id,user_id,kind,revision,changed,active) VALUES('n',1,'monitor',2,0,1)")
    for version in (1, 2):
        base.execute("INSERT INTO work_versions(item_id,revision,created,body_enc) VALUES('n',?,0,?)",
                     (version, security.encrypt(str(version))))
    base.execute("INSERT INTO work_digests(item_id,day,created,body_enc) VALUES('n','2026-03-01',0,?)",
                 (security.encrypt('daily'),))
    report = manage.verify_backup(backup_of(base, env, monkeypatch))
    assert report["ok"] and report["work_items"] == {"ok": 3, "failed": 0}
    new_key = Fernet.generate_key()
    manage._rotated_copy(base, state.CFG, new_key.decode('ascii'))
    cipher = Fernet(new_key)
    versions = base.execute("SELECT body_enc FROM work_versions ORDER BY revision")
    assert [cipher.decrypt(row[0]) for row in versions] == [b"1", b"2"]
    assert cipher.decrypt(base.execute("SELECT body_enc FROM work_digests").fetchone()[0]) == b"daily"


def test_backup_and_rotation_skip_only_cleared_pending_payloads(base, env, monkeypatch):
    import chat_pending

    add_rows(base, tokens=0, files=())
    base.execute("INSERT INTO chats(id,user_id,created,updated) VALUES('c',1,0,0)")
    for pid in ("closed", "waiting"):
        base.execute("INSERT INTO messages(id,chat_id,role,content,status,via,created)"
                     " VALUES(?,'c','assistant','','done','server',0)", (pid,))
        base.execute("INSERT INTO chat_pending(id,chat_id,message_id,kind,payload,view,created)"
                     " VALUES(?,'c',?,'ask',?,?,0)", (pid, pid, security.encrypt('{}').decode('ascii'),
                                                        security.encrypt('{}').decode('ascii')))
    base.execute(f"UPDATE chat_pending SET {chat_pending.RESOLVE}, outcome='answer' WHERE id='closed'", (T0,))
    report = manage.verify_backup(backup_of(base, env, monkeypatch))
    assert report["ok"] and report["pending"] == {"ok": 2, "failed": 0}
    new_key = Fernet.generate_key()
    manage._rotated_copy(base, state.CFG, new_key.decode('ascii'))
    assert tuple(base.execute("SELECT payload, view FROM chat_pending WHERE id='closed'").fetchone()) == ("", "")
    for value in base.execute("SELECT payload, view FROM chat_pending WHERE id='waiting'").fetchone():
        assert Fernet(new_key).decrypt(value.encode('ascii')) == b'{}'
    base.execute("UPDATE chat_pending SET payload = CASE id WHEN 'closed' THEN 'broken' ELSE '' END")
    monkeypatch.setattr(state, "CFG", dataclasses.replace(state.CFG, data_key=new_key.decode('ascii')))
    report = manage.verify_backup(backup_of(base, env, monkeypatch))
    assert not report["ok"] and report["pending"] == {"ok": 1, "failed": 2}


def test_verify_backup_of_a_whole_copy(base, env, monkeypatch):
    add_rows(base)
    copy = backup_of(base, env, monkeypatch)
    working = digest(env.db_path)
    out = manage.verify_backup()
    assert out["ok"] is True and out["problems"] == []
    assert out["backup"] == "studio-20261020.db" and out["size"] == copy.stat().st_size
    assert out["at"] == copy.stat().st_mtime
    assert out["integrity"] == "ok" and out["schema_from"] == out["schema_to"] == db.VERSION and out["users"] == 1
    assert out["tokens"] == {"ok": 3, "failed": 0} and out["exa_keys"] == {"ok": 0, "failed": 0}
    assert out["files"] == {"state": "ok", "present": 2, "missing": 1, "mismatched": 0, "checked": 3, "total": 3}
    assert digest(env.db_path) == working                          # рабочая база не тронута
    assert tmp_files(env) == []                                    # временной копии не осталось
    text = json.dumps(out)
    assert "secret-login" not in text and "u1/" not in text and "key-" not in text


@pytest.mark.integration
def test_verify_backup_of_an_old_schema_steps_it_up(base, env):
    """Копия прежней версии: шаги db.STEPS на временной копии проходят — «схема 8 → VERSION»."""
    folder = env.media_dir / "backup"
    folder.mkdir()
    old = sqlite3.connect(folder / "studio-20270101.db")
    old.executescript("PRAGMA synchronous=OFF;\n"           # автокоммит на оператор: с fsync — ~0,8 с
                      + db.SCHEMA.split(db.INDEXES_9)[0] + "\nPRAGMA user_version = 8;")   # шаги 9+ — после INDEXES_9
    old.execute("INSERT INTO users(login, name, pw_hash, created) VALUES ('a', 'a', 'x', 1)")
    old.commit()
    old.close()
    out = manage.verify_backup()
    assert out["ok"] is True and (out["schema_from"], out["schema_to"]) == (8, db.VERSION)
    with closing(sqlite3.connect(folder / "studio-20270101.db")) as original:
        assert original.execute("PRAGMA user_version").fetchone()[0] == 8


def test_verify_backup_of_garbage_fails_and_cleans_up(base, env):
    folder = env.media_dir / "backup"
    folder.mkdir()
    (folder / "studio-20270101.db").write_bytes(b"not a database at all " * 300)
    out = manage.verify_backup()
    assert out["ok"] is False and out["integrity"] == "broken" and out["problems"]
    assert tmp_files(env) == []


def test_verify_backup_of_a_damaged_copy_fails(base, env, monkeypatch):
    add_rows(base, files=())
    copy = backup_of(base, env, monkeypatch)
    raw = bytearray(copy.read_bytes())
    raw[100:4096] = b"\xa5" * (4096 - 100)                         # страница схемы испорчена, заголовок цел
    copy.write_bytes(bytes(raw))
    out = manage.verify_backup()
    assert out["ok"] is False and out["integrity"] == "broken"
    assert tmp_files(env) == []


def test_verify_backup_of_an_empty_base_is_not_a_pass(base, env):
    """Схема 0 — пустой или чужой файл: migrate налил бы в него свежую схему и «прошёл»."""
    folder = env.media_dir / "backup"
    folder.mkdir()
    other = sqlite3.connect(folder / "studio-20270101.db")
    other.execute("CREATE TABLE notes(x)")
    other.close()
    out = manage.verify_backup()
    assert out["ok"] is False and out["schema_from"] == 0 and out["schema_to"] is None
    assert any("пуст" in p for p in out["problems"])


def test_verify_backup_of_a_newer_schema_is_skipped_without_alarm(base, env, monkeypatch, capsys):
    """После отката на прежний код база новее кода — штатно: ночная проверка не проходит, но и не тревожит
    администраторов и не роняет юнит каждую ночь до возврата вперёд."""
    add_rows(base, files=())
    backup_of(base, env, monkeypatch)
    monkeypatch.setattr(db, "VERSION", db.VERSION - 1)
    out = manage.verify_backup()
    assert out["ok"] is False and out["skipped"] is True and out["problems"] == [] and out["schema_to"] is None
    assert manage.main(["verify-backup"]) == 0
    capsys.readouterr()
    stored = manage.last_check(base)
    assert stored["ok"] is False and stored["skipped"] is True and stored["notified"] is True


def test_verify_backup_without_users_is_not_a_pass(base, env, monkeypatch):
    backup_of(base, env, monkeypatch)
    out = manage.verify_backup()
    assert out["ok"] is False and out["users"] == 0 and any("учёт" in p for p in out["problems"])


def test_verify_backup_with_another_key_cannot_read_the_tokens(base, env, monkeypatch):
    add_rows(base)
    backup_of(base, env, monkeypatch)
    import dataclasses
    monkeypatch.setattr(state, "CFG", dataclasses.replace(state.CFG, data_key=Fernet.generate_key().decode()))
    out = manage.verify_backup()
    assert out["ok"] is False and out["tokens"] == {"ok": 0, "failed": 3}
    assert any("STUDIO_DATA_KEY" in p for p in out["problems"])


def test_verify_backup_checks_the_exa_keys_too(base, env, monkeypatch):
    """Ключи Exa учёток — тем же STUDIO_DATA_KEY: чужим ключом зашифрованный — провал словами, без значения."""
    add_rows(base, users=3, files=())
    ids = [r[0] for r in base.execute("SELECT id FROM users ORDER BY id")]
    base.execute("UPDATE users SET exa_key = ? WHERE id = ?", (security.encrypt("exa-good-key"), ids[0]))
    base.execute("UPDATE users SET exa_key = ? WHERE id = ?",
                 (Fernet(Fernet.generate_key()).encrypt(b"exa-alien-key"), ids[1]))
    backup_of(base, env, monkeypatch)
    out = manage.verify_backup()
    assert out["ok"] is False and out["exa_keys"] == {"ok": 1, "failed": 1} and out["tokens"] == {"ok": 3, "failed": 0}
    assert "ключи Exa не расшифрованы: 1 из 2 — проверьте данные копии и STUDIO_DATA_KEY" in out["problems"]
    assert "exa-" not in json.dumps(out, ensure_ascii=False)


def test_verify_backup_checks_the_share_links_too(base, env, monkeypatch):
    """Ссылки «Поделиться» — ключ ссылки и снимок шифром того же STUDIO_DATA_KEY: чужой ключ — провал словами.
    Снимок без шифра (копия до шага 36: его зашифрует `chat_shares.seal()` при старте) не считается."""
    add_rows(base, files=())
    uid = base.execute("SELECT MIN(id) FROM users").fetchone()[0]
    alien = Fernet(Fernet.generate_key())
    for n, (token, sealed) in enumerate(((security.encrypt("t0"), security.encrypt("{}")),
                                         (alien.encrypt(b"t1"), alien.encrypt(b"{}")),
                                         (security.encrypt("t2"), None))):
        base.execute("INSERT INTO chat_shares(id, user_id, token_hash, token_enc, pin_hash, snapshot, created, sealed)"
                     " VALUES (?, ?, ?, ?, 'p', '{}', ?, ?)", (f"s{n}", uid, f"h{n}", token, T0, sealed))
    base.execute("UPDATE chat_shares SET label = ? WHERE id = 's2'", (alien.encrypt(b"label"),))
    backup_of(base, env, monkeypatch)
    out = manage.verify_backup()
    assert out["ok"] is False and out["shares"] == {"ok": 3, "failed": 3} and out["tokens"] == {"ok": 3, "failed": 0}
    assert "ссылки «Поделиться» не расшифрованы: 3 из 6 — проверьте данные копии и STUDIO_DATA_KEY" in out["problems"]


@pytest.mark.parametrize("broken", ["who_enc", "secret_enc"])
def test_verify_backup_checks_open_webui_account_fields(base, env, monkeypatch, broken):
    add_rows(base, files=())
    uid = base.execute("SELECT MIN(id) FROM users").fetchone()[0]
    who, secret = security.encrypt("{}"), security.encrypt("{}")
    base.execute("INSERT INTO owui_accounts(user_id, label, base_url, who_enc, secret_enc, state, created, used)"
                 " VALUES (?, 'test', 'https://example.com', ?, ?, 'ok', ?, ?)", (uid, who, secret, T0, T0))
    base.execute(f"UPDATE owui_accounts SET {broken} = X'00'")
    backup_of(base, env, monkeypatch)
    out = manage.verify_backup()
    assert out["ok"] is False and out["owui"] == {"ok": 1, "failed": 1}


def test_verify_backup_with_the_share_down(base, env, monkeypatch, tmp_path):
    """Копия — по явному пути, шары нет: «шара недоступна», файлы не проверены, итог — провал."""
    add_rows(base)
    copy = backup_of(base, env, monkeypatch)
    moved = tmp_path / "copy.db"
    copy.replace(moved)
    import shutil
    shutil.rmtree(env.media_dir)
    out = manage.verify_backup(moved)
    assert out["ok"] is False and out["files"]["state"] == "down" and out["files"]["checked"] == 0
    assert out["tokens"] == {"ok": 3, "failed": 0}
    assert any("шара" in p for p in out["problems"])


def test_verify_backup_checks_files_only_for_its_time(base, env, monkeypatch):
    add_rows(base)
    backup_of(base, env, monkeypatch)
    ticks = iter(range(0, 10_000, 100))
    monkeypatch.setattr(clock, "NOW", lambda: float(next(ticks)))
    monkeypatch.setattr(manage, "VERIFY_FILES_SEC", 250)
    out = manage.verify_backup()
    assert out["files"]["state"] == "partial" and 0 < out["files"]["checked"] < 3 and out["files"]["total"] == 3
    assert out["ok"] is True                                     # шара отвечает, проверено не всё — не провал


def test_verify_backup_file_time_starts_after_the_copy(base, env, monkeypatch):
    """Срок VERIFY_FILES_SEC — на файлы: медленная копия и migrate его не съедают («проверено 0» при ok)."""
    add_rows(base)
    backup_of(base, env, monkeypatch)
    now = [0.0]
    monkeypatch.setattr(clock, "NOW", lambda: now[0])
    real = shutil.copyfile

    def slow_copy(src, dst):
        now[0] += manage.VERIFY_FILES_SEC + 1
        return real(src, dst)

    monkeypatch.setattr(shutil, "copyfile", slow_copy)
    out = manage.verify_backup()
    assert out["files"] == {"state": "ok", "present": 2, "missing": 1, "mismatched": 0, "checked": 3, "total": 3}
    assert out["ok"] is True and out["took"] > manage.VERIFY_FILES_SEC


@pytest.mark.parametrize("broken", ["totp", "project_memory"])
def test_verify_backup_checks_totp_and_project_memory(base, env, monkeypatch, broken):
    add_rows(base, files=())
    base.execute("UPDATE users SET totp_secret = ?", ("bad" if broken == "totp" else security.encrypt("totp"),))
    base.execute("INSERT INTO chat_project_memory SELECT 'memory', id, ?, ? FROM chat_projects",
                 ("bad" if broken == "project_memory" else security.encrypt("memory"), T0))
    backup_of(base, env, monkeypatch)
    out = manage.verify_backup()
    assert not out["ok"] and out[broken] == {"ok": 0, "failed": 1}
    assert out["totp" if broken == "project_memory" else "project_memory"] == {"ok": 1, "failed": 0}
    assert len(out["problems"]) == 1


def test_verify_backup_counts_wrong_media_size_and_type_without_names(base, env, monkeypatch):
    add_rows(base)
    paths = [state.CFG.media_dir / row[0] for row in base.execute("SELECT rel_path FROM media ORDER BY id")]
    paths[0].write_bytes(b"")
    paths[1].unlink()
    paths[1].mkdir()
    backup_of(base, env, monkeypatch)
    out = manage.verify_backup()
    assert out["files"] == {"state": "ok", "present": 0, "missing": 1, "mismatched": 2, "checked": 3, "total": 3}
    assert "a.png" not in json.dumps(out) and "b.png" not in json.dumps(out)


def test_verify_backup_without_room_for_the_copy_does_not_copy(base, env, monkeypatch):
    """Временная копия — на диске рабочей базы: места меньше копии с запасом — не копировать (ENOSPC уронил
    бы запись рабочей базы), «мало места», провал."""
    add_rows(base)
    copy = backup_of(base, env, monkeypatch)
    room = copy.stat().st_size + manage.VERIFY_RESERVE - 1
    monkeypatch.setattr(shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(10 ** 12, 0, room))
    copied = []
    monkeypatch.setattr(shutil, "copyfile", lambda src, dst: copied.append(dst))
    out = manage.verify_backup()
    assert out["ok"] is False and copied == [] and out["integrity"] is None
    assert out["backup"] == "studio-20261020.db" and any("мало места" in p for p in out["problems"])
    assert tmp_files(env) == []


def test_verify_backup_command_codes(base, env, monkeypatch, capsys, tmp_path):
    assert manage.main(["verify-backup"]) == 2                   # копий нет
    assert "копи" in json.loads(capsys.readouterr().out)["problems"][0]
    add_rows(base)
    copy = backup_of(base, env, monkeypatch)
    capsys.readouterr()
    assert manage.main(["verify-backup"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert manage.main(["verify-backup", str(copy)]) == 0
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"junk" * 1000)
    assert manage.main(["verify-backup", str(junk)]) == 1
    assert manage.main(["verify-backup", str(tmp_path / "nope.db")]) == 2
    assert manage.main(["verify-backup", "a", "b"]) == 2


def test_verify_backup_copy_gone_between_is_file_and_stat(base, env, monkeypatch, capsys):
    """Копию между is_file и stat убрала уборка backup() или мигнула шара: итог «копии нет» и код 2,
    а не трейсбек мимо JSON."""
    add_rows(base)
    copy = backup_of(base, env, monkeypatch)
    capsys.readouterr()
    real_stat, real_is_file = Path.stat, Path.is_file

    def gone(self, *args, **kwargs):
        if self == copy:
            raise FileNotFoundError(2, "No such file", str(self))
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_file", lambda self, **kw: self == copy or real_is_file(self, **kw))
    monkeypatch.setattr(Path, "stat", gone)
    out = manage.verify_backup()
    assert out["backup"] is None and out["ok"] is False and out["problems"] == ["копий базы нет (или шара недоступна)"]
    assert manage.main(["verify-backup"]) == 2
    assert json.loads(capsys.readouterr().out)["backup"] is None
    assert tmp_files(env) == []


# ---- панель -------------------------------------------------------------------------

@pytest.fixture
def check(monkeypatch):
    monkeypatch.setattr(admin, "CHECK", None)


def wait_done(studio):
    for _ in range(200):
        body = studio.c.get("/api/admin/backup-check").json()
        if body["state"] == "done":
            return body
        time.sleep(0.01)
    raise AssertionError("проверка не кончилась")


def test_admin_backup_check_runs_once(studio, monkeypatch, check, caplog):
    make_user(studio, "owner", is_admin=True); signin(studio, "owner")
    assert studio.c.get("/api/admin/backup-check").json() == {"state": "idle"}
    go = threading.Event()

    def slow(path=None):
        go.wait(5)
        return {"ok": True, "problems": []}

    monkeypatch.setattr(manage, "verify_backup", slow)
    with caplog.at_level(logging.INFO, logger="studio"):
        r = studio.c.post("/api/admin/backup-check")
        assert r.status_code == 202 and r.json() == {"state": "running"}
        again = studio.c.post("/api/admin/backup-check")
        assert again.status_code == 409 and again.json()["detail"]["code"] == "running"
        assert studio.c.get("/api/admin/backup-check").json() == {"state": "running"}
        go.set()
        assert wait_done(studio) == {"state": "done", "result": {"ok": True, "problems": []}}
    assert "backup-check: ok" in caplog.text
    assert studio.c.post("/api/admin/backup-check").status_code == 202      # кончилась — можно снова


@pytest.mark.file_db
def test_admin_backup_check_of_the_real_copy_says_only_numbers(studio, env, check, caplog):
    make_user(studio, "owner", is_admin=True); signin(studio, "owner")
    assert manage.main(["backup"]) == 0
    with caplog.at_level(logging.INFO, logger="studio"):
        assert studio.c.post("/api/admin/backup-check").status_code == 202
        body = wait_done(studio)
    result = body["result"]
    assert result["ok"] is True and result["users"] == 1 and result["backup"].startswith("studio-")
    assert "owner" not in json.dumps(body) and str(env.media_dir) not in json.dumps(body)
    assert "backup-check: ok" in caplog.text and "owner" not in caplog.text


def test_admin_backup_check_failure_is_said_and_logged(studio, monkeypatch, check, caplog):
    make_user(studio, "owner", is_admin=True); signin(studio, "owner")

    def broken(path=None):
        raise RuntimeError("/secret/path")

    monkeypatch.setattr(manage, "verify_backup", broken)
    with caplog.at_level(logging.INFO, logger="studio"):
        studio.c.post("/api/admin/backup-check")
        result = wait_done(studio)["result"]
    assert result["ok"] is False and result["problems"] and "/secret/path" not in json.dumps(result)
    assert "backup-check: fail" in caplog.text and "/secret/path" not in caplog.text


def test_admin_backup_check_is_only_for_admins(studio, check):
    make_user(studio, "bob"); signin(studio, "bob")
    assert studio.c.post("/api/admin/backup-check").status_code == 403
    assert studio.c.get("/api/admin/backup-check").status_code == 403


# ---- ночная проверка: итог в базе, панель, уведомление ---------------------------------------

def test_verify_command_stores_a_short_result_only_for_the_newest_copy(base, env, monkeypatch):
    """Итог жил только в памяти службы: о копии, которая не поднимается, владелец узнавал при восстановлении."""
    add_rows(base)
    monkeypatch.setattr(clock, "NOW", lambda: 1_792_454_400.0)
    assert manage.main(["verify-backup"]) == 2                   # копий нет — тоже провал, и он записан
    missing = manage.last_check(base)
    assert missing.pop("database_ok") is False
    assert missing.pop("files")["state"] == "skipped"
    assert missing == {"ok": False, "skipped": False, "problems": 1, "at": 1_792_454_400.0, "backup_at": None,
                                       "notified": False}
    copy = backup_of(base, env, monkeypatch)
    assert manage.main(["verify-backup"]) == 0
    stored = manage.last_check(base)
    complete = stored.copy()
    assert stored.pop("database_ok") is True
    assert stored.pop("files")["state"] == "ok"
    assert stored == {"ok": True, "skipped": False, "problems": 0, "at": 1_792_454_400.0, "backup_at": copy.stat().st_mtime,
                      "notified": True}
    assert manage.main(["verify-backup", str(copy)]) == 0          # явный путь — не «последняя проверка»
    assert manage.last_check(base) == complete
    raw = base.execute("SELECT value FROM settings WHERE key = ?", (manage.CHECK_KEY,)).fetchone()[0]
    assert "secret-login" not in raw and "studio-2026" not in raw and "backup" not in raw.replace("backup_at", "")


@pytest.fixture
def sent(monkeypatch):
    calls = []
    monkeypatch.setattr(admin.push, "notify_later",
                        lambda uid, body, href, tag, *, title: calls.append((uid, body, href, title)))
    return calls


def test_failed_nightly_check_is_pushed_to_active_admins_once(studio, sent):
    owner = make_user(studio, "owner", is_admin=True)
    gone = make_user(studio, "gone", is_admin=True)
    state.DB.execute("UPDATE users SET disabled = 1 WHERE id = ?", (gone,))
    make_user(studio, "bob")
    manage.record_check(state.DB, {"ok": False, "problems": ["a", "b"], "at": None})
    assert admin.notify_failed_check() == 1
    assert sent == [(owner, {"ru": admin.CHECK_NOTICE["ru"].format(2), "en": admin.CHECK_NOTICE["en"].format(2)},
                     "admin", push.STUDIO)]
    assert admin.notify_failed_check() == 0 and len(sent) == 1        # один раз
    manage.record_check(state.DB, {"ok": True, "problems": [], "at": None})
    assert admin.notify_failed_check() == 0
    manage.record_check(state.DB, {"ok": False, "problems": ["a"], "at": None}, notified=True)   # из панели
    assert admin.notify_failed_check() == 0 and len(sent) == 1


@pytest.mark.file_db
def test_failed_copy_notifies_once_without_erasing_the_last_good_copy(studio, env, monkeypatch, sent):
    owner = make_user(studio, "owner", is_admin=True)
    copy = backup_of(state.DB, env, monkeypatch)
    before = digest(copy)
    assert manage.main(["verify-backup"]) == 0
    previous_check = manage.last_check(state.DB)

    def write_failure(*args, **kwargs):
        raise OSError("copy failed")

    with monkeypatch.context() as fault:
        fault.setattr(shutil, "copyfile", write_failure)
        assert manage.main(["backup"]) == 1
    assert digest(copy) == before and manage.last_check(state.DB) == previous_check
    signin(studio, "owner")
    storage = studio.c.get("/api/admin/storage").json()
    assert storage["copy"] == {"ok": False, "at": clock.NOW()}
    assert storage["backup"]["at"] == copy.stat().st_mtime
    assert admin.notify_failed_check() == 1
    assert sent == [(owner, admin.COPY_NOTICE, "admin", push.STUDIO)]
    assert admin.notify_failed_check() == 0

    assert manage.main(["backup"]) == 0
    assert manage.last_copy(state.DB)["ok"] is True
    assert admin.notify_failed_check() == 0 and len(sent) == 1


def test_backup_removes_local_snapshots_of_killed_runs(base, env, monkeypatch):
    """Убитый процесс оставлял снимок размером с базу рядом с ней навсегда: уборка шла только на шаре."""
    add_rows(base, tokens=0, files=())
    left = env.db_path.with_name(".studio-20000101.db.part")
    left.write_bytes(b"x" * 100)
    keep = env.db_path.with_name(".studio-notes.part")
    keep.write_bytes(b"x")
    backup_of(base, env, monkeypatch)
    assert not left.exists() and keep.exists()


def test_a_copy_that_never_ran_is_pushed_to_active_admins_once(studio, sent):
    """Юнит не дошёл до manage.py — итог копирования не меняется: старше admin.COPY_STALE_SEC — один push; новый
    итог сбрасывает отметку; записи нет вовсе — молчим. Порог панели — тот же, из ответа сервера."""
    owner = make_user(studio, "owner", is_admin=True)
    assert admin.notify_stale_copy() == 0                                  # копий ещё не было
    at = clock.NOW()
    studio.clock[0] += admin.COPY_STALE_SEC + 1
    assert admin.notify_stale_copy() == 1
    assert admin.notify_stale_copy() == 0
    assert sent == [(owner, admin.STALE_NOTICE, "admin", push.STUDIO)]
    sent.clear()
    at = clock.NOW()
    manage._record_result(state.DB, manage.COPY_KEY, {"ok": True, "at": at, "notified": True})
    studio.clock[0] = at + admin.COPY_STALE_SEC
    assert admin.notify_stale_copy() == 0
    studio.clock[0] += 1
    assert admin.notify_stale_copy() == 1
    assert sent == [(owner, admin.STALE_NOTICE, "admin", push.STUDIO)]
    assert admin.notify_stale_copy() == 0 and admin.notify_failed_check() == 0 and len(sent) == 1
    manage._record_result(state.DB, manage.COPY_KEY, {"ok": True, "at": clock.NOW(), "notified": True})
    studio.clock[0] += admin.COPY_STALE_SEC + 1
    assert admin.notify_stale_copy() == 1 and len(sent) == 2
    signin(studio, "owner")
    assert studio.c.get("/api/admin/storage").json()["stale_sec"] == admin.COPY_STALE_SEC == 36 * 3600


def test_overlapping_backups_do_not_share_a_part_file(base, env, monkeypatch):
    add_rows(base, tokens=0, files=())
    monkeypatch.setattr(clock, "NOW", lambda: T0)
    copying, release = threading.Event(), threading.Event()
    first_result = []
    real_copy, real_connect = shutil.copyfile, sqlite3.connect
    lock_path = env.db_path.with_name(f".{env.db_path.name}.backup-lock")

    def connect(path, *args, **kwargs):
        if path == lock_path:
            kwargs["timeout"] = 0  # проверить занятость настоящей блокировки без таймера и повтора SQLite
        return real_connect(path, *args, **kwargs)

    def copy_file(source, dest):
        if threading.current_thread() is first:
            copying.set()
            if not release.wait(10):
                raise TimeoutError("first copy was not released")
        return real_copy(source, dest)

    monkeypatch.setattr(sqlite3, "connect", connect)
    monkeypatch.setattr(shutil, "copyfile", copy_file)
    first = threading.Thread(target=lambda: first_result.append(manage.backup()), daemon=True)
    first.start()
    try:
        assert copying.wait(5), "first backup did not reach the copy"
        assert manage.backup() == 1
    finally:
        release.set()
        first.join(5)
    assert first_result == [0]
    assert manage.backup() == 0
    assert len(list((env.media_dir / "backup").iterdir())) == 1


@pytest.mark.integration  # Для каждого поля реальная копия и проверка с двумя разными ключами.
@pytest.mark.parametrize("category,statement", [
    ("smtp", "INSERT INTO settings(key,value) VALUES('smtp',?)"),
    ("cleaner_gateway", "INSERT INTO settings(key,value) VALUES('cleaner_gateway',?)"),
    ("mcp", "INSERT INTO mcp_servers(user_id,name,url,secret_enc) VALUES(1,'test','https://mcp.test',?)"),
    ("studio_cli", "INSERT INTO studio_cli(id,enabled,settings,token_enc) VALUES(1,1,'{}',?)"),
    ("mirrors", "INSERT INTO project_mirrors(source,project,destination,root,name_key,location)"
                " VALUES(1,'project',1,'root','copy',?)"),
    ("mirrors", "INSERT INTO mirror_groups(user_id, exclude) VALUES(1, ?)"),
    ("mirrors", "INSERT INTO mirror_groups(user_id,exclude,exclude_patterns) VALUES(1,x'01',?)"),
    ("mirrors", "INSERT INTO mirror_copies(grp, agent, file_revisions) VALUES((SELECT min(id) FROM mirror_groups), 1, ?)"),
    ("mirrors", "INSERT INTO mirror_copies(grp, agent, held) VALUES((SELECT min(id) FROM mirror_groups), 1, ?)"),
])
def test_verify_detects_wrong_key_with_only_one_encrypted_setting(base, env, monkeypatch, category, statement):
    add_rows(base, tokens=0, files=())
    if category == "mirrors":
        base.execute("INSERT INTO agents(user_id,name,key_hash,has_pin,projects_root,cc_version,created,last_seen)"
                     " VALUES(1,'host','hash',0,'root','1',0,0)")
        base.execute("INSERT INTO mirror_groups(user_id) VALUES(1)")  # без исключений: шифра в ней нет
    base.execute(statement, (security.encrypt("{}"),))
    backup_of(base, env, monkeypatch)
    assert manage.verify_backup()[category] == {"ok": 1, "failed": 0}
    monkeypatch.setattr(state, "CFG", dataclasses.replace(state.CFG, data_key=Fernet.generate_key()))
    out = manage.verify_backup()
    assert out[category] == {"ok": 0, "failed": 1}
    assert out["ok"] is False


@pytest.mark.integration  # Повреждение одного поля в каждой отдельной копии на диске.
@pytest.mark.parametrize("column", ["path_enc", "name_enc", "content_digest"])
def test_backup_checks_each_encrypted_file_link_field(base, env, monkeypatch, column):
    add_rows(base, tokens=0, files=())
    sid = base.execute("INSERT INTO mcp_servers(user_id,name,url,secret_enc) VALUES(1,'mcp','https://mcp.test',?)",
                       (security.encrypt("synthetic"),)).lastrowid
    fields = {name: security.encrypt(name).decode() for name in ("path_enc", "name_enc", "content_digest")}
    fields[column] = "invalid"
    base.execute("INSERT INTO file_links(id, token_hash, user_id, server_id, stamp, path_enc, name_enc, "
                 " created, expires, content_digest) VALUES('link','hash',1,?,'stamp',?,?,1,2,?)",
                 (sid, fields["path_enc"], fields["name_enc"], fields["content_digest"]))
    backup_of(base, env, monkeypatch)
    report = manage.verify_backup()
    assert not report["ok"] and report["file_links"] == {"ok": 2, "failed": 1}
    assert all(value not in str(report["problems"]) for value in fields.values())


def test_data_key_rotation_preserves_totp_and_mcp_identity_and_keeps_the_source(base, env, monkeypatch, tmp_path):
    import access
    import cleaner_route
    import mcp_sources
    import mirror_groups as mg
    import totp

    add_rows(base, files=())
    monkeypatch.setattr(state, "DB", base)
    base.execute("INSERT INTO agents(user_id,name,key_hash,has_pin,projects_root,cc_version,created,last_seen)"
                 " VALUES(1,'host','hash',0,'root','1',0,0)")
    grp = mg.create_group(1)
    mg.set_exclusions(grp, ["keep"], ["**/*.tmp"])
    copy = mg.add(grp, 1, "0123456789abcdef", None, None, None)
    mg.save_file_revisions(copy, {"one": "a" * 32})
    base.execute("INSERT INTO knowledge_bases VALUES('kb',1,'documents',1,NULL)")
    base.execute("INSERT INTO kb_documents(id,kb_id,user_id,name,chars,state,created)"
                 " VALUES('doc','kb',1,'book.xlsx',0,'ready',1)")
    base.execute("INSERT INTO kb_originals VALUES ('doc',?,?,2)",
                 (security.encrypt(base64.b64encode(b'PK').decode()), security.encrypt('[]')))
    original_key = state.CFG.data_key
    shared = security.encrypt("{}")
    sid = base.execute("INSERT INTO mcp_servers(user_id, name, url, secret_enc) VALUES(1, 'mcp', 'https://mcp.test', ?)",
                       (shared,)).lastrowid
    setup = base64.b32encode(b"a-synthetic-totp-key").decode("ascii")
    base.execute("UPDATE users SET totp_secret = ? WHERE id = 1", (security.encrypt(setup),))
    base.execute("INSERT INTO studio_cli(id,enabled,settings,token_enc) VALUES(1,1,'{}',?)", (shared,))
    base.execute("INSERT INTO totp_backup VALUES(1, ?)", (totp._backup_digest(1, "bbccddeeff"),))
    base.execute("INSERT INTO settings(key, value) VALUES(?, ?)",
                 (cleaner_route.SETTINGS_KEY, security.encrypt(json.dumps({"forced": True, "web": True}))))
    identity = access.studio_user(1, sid)
    stamp = mcp_sources.stamp(shared)
    original = digest(env.db_path)
    target = tmp_path / "rotated.db"
    new_key = Fernet.generate_key().decode("ascii")
    assert manage.rotate_data_key(target, {"STUDIO_NEW_DATA_KEY": new_key}) == 0
    assert digest(env.db_path) == original and (tmp_path / "rotated.db.before").is_file()
    assert manage.rotate_data_key(target, {"STUDIO_NEW_DATA_KEY": new_key}) == 2

    monkeypatch.setenv("STUDIO_DATA_KEY", new_key)
    monkeypatch.setattr(state, "CFG", dataclasses.replace(state.CFG, data_key=new_key))
    assert manage.verify_backup(target)["ok"] is True
    assert manage.verify_backup(target)["mirrors"]["failed"] == 0
    assert manage.verify_backup(target)["knowledge_files"] == {"ok": 2, "failed": 0}
    with closing(db.connect(target)) as conn:
        monkeypatch.setattr(state, "DB", conn)
        assert mg.exclusion_policy(grp) == (["keep"], ["**/*.tmp"])
        assert mg.file_revisions(copy) == {"one": "a" * 32}
        ciphertext = conn.execute("SELECT secret_enc FROM mcp_servers WHERE id = ?", (sid,)).fetchone()[0]
        assert ciphertext != shared and security.decrypt(ciphertext) == "{}"
        rotated = conn.execute("SELECT token_enc FROM studio_cli").fetchone()[0]
        assert rotated != shared and security.decrypt(rotated) == "{}"
        assert mcp_sources.stamp(ciphertext) == stamp and access.studio_user(1, sid) == identity
        assert totp.enabled(1) and totp._accept(1, "bbccd-deeff", None)
        assert cleaner_route.settings()["web"] and cleaner_route.settings()["forced"]
        monkeypatch.setattr(state, "CFG", dataclasses.replace(state.CFG, data_key=original_key))
        assert cleaner_route.settings()["reenter"] and cleaner_route.settings()["web"]


def test_rotation_with_unreadable_data_leaves_neither_output(base, env, tmp_path):
    add_rows(base, files=())
    base.execute("UPDATE users SET exa_key = 'unreadable'")
    original = digest(env.db_path)
    target = tmp_path / "rotated.db"
    assert manage.rotate_data_key(target, {"STUDIO_NEW_DATA_KEY": Fernet.generate_key().decode("ascii")}) == 1
    assert digest(env.db_path) == original
    assert not list(tmp_path.glob("rotated.db*")) and not list(tmp_path.glob(".studio-rotate-*"))


def test_rehearsal_uses_plain_http_on_the_wire_and_keeps_https_cookies(monkeypatch, http_without_tls):
    origin = "https://studio.example.com"
    requests = []

    def wire(_, request):
        requests.append((request.url.scheme, request.headers))
        if request.url.path == "/login":
            return httpx.Response(303, headers={"Set-Cookie": "studio=synthetic; Secure; Path=/"})
        return httpx.Response(200, content=b"file")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", wire)
    with httpx.Client(base_url=origin, transport=manage._RehearsalTransport(uds="/isolated.sock")) as client:
        client.post("/login", headers={"Origin": origin})
        assert client.get("/api/media/file").content == b"file"
    assert [scheme for scheme, _ in requests] == ["http", "http"]
    assert requests[0][1]["origin"] == origin
    assert requests[1][1]["cookie"] == "studio=synthetic"


def test_reconcile_media_compares_references_and_thumbnails_without_writes(base, env, monkeypatch, capsys):
    import media

    add_rows(base, tokens=0, files=())
    mid, rel = media._plan(1, "image/png")
    _, removed = media._plan(1, "image/png")
    _, extra = media._plan(1, "image/png")
    folder = state.CFG.media_dir
    (folder / rel).parent.mkdir(parents=True)
    (folder / rel).write_bytes(b"kept")
    (folder / extra).write_bytes(b"old mtime does not matter")
    for key, path, thumb in ((mid, rel, 1), (Path(removed).stem, removed, 0)):
        base.execute("INSERT INTO media(id,user_id,rel_path,mime,size,has_thumb,download_name,created)"
                     " VALUES(?,1,?,'image/png',4,?,'x',?)", (key, path, thumb, T0))
    copy = backup_of(base, env, monkeypatch)
    before = copy.read_bytes()
    thumb = str(Path(rel).with_name(f"{mid}.thumb.webp")).replace("\\", "/")
    monkeypatch.delenv("STUDIO_DATA_KEY", raising=False)
    monkeypatch.setenv("STUDIO_MEDIA_DIR", str(folder))
    capsys.readouterr()
    assert manage.main(["reconcile-media", str(copy), "--list"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "expected": 3, "available": 2, "missing": 2, "extra": 1,
        "missing_paths": sorted([removed, thumb]), "extra_paths": [extra],
    }
    assert copy.read_bytes() == before and (folder / extra).exists()


@pytest.mark.parametrize("available", [True, False])
def test_rehearsal_finalizes_local_process_and_records_result(base, env, monkeypatch, capsys, available):
    import subprocess

    add_rows(base, tokens=0, files=())
    copy = backup_of(base, env, monkeypatch)
    original = copy.read_bytes()
    key = state.CFG.data_key
    monkeypatch.setenv("STUDIO_DATA_KEY", key.decode() if isinstance(key, bytes) else key)
    monkeypatch.setattr(manage, "time", SimpleNamespace(monotonic=lambda: T0, sleep=lambda _: None))
    monkeypatch.setattr(clock, "NOW", lambda: T0)
    events = []
    scratch = []

    class Process:
        def __init__(self, args, *, env, stdout, stderr):
            assert "--uds" in args and "--no-access-log" in args
            assert env["STUDIO_REHEARSAL_CHILD"] == "1"
            private = Path(env["STUDIO_DB"])
            assert private.is_file() and private != copy
            scratch.append(private.parent)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            events.append("exit")

        def poll(self):
            return None if available else 1

        def terminate(self):
            events.append("terminate")

        def wait(self, timeout=None):
            events.append(("wait", timeout))
            if not available and timeout is not None:
                raise subprocess.TimeoutExpired("test", timeout)

        def kill(self):
            events.append("kill")

    class Client:
        def get(self, url):
            if url == "/health":
                return httpx.Response(200, json={"status": "ok"})
            assert url.startswith("/api/media/")
            return httpx.Response(200, content=b"Studio rehearsal\n")

        def post(self, url, *, data, headers):
            assert url == "/login" and set(data) == {"login", "password"}
            return SimpleNamespace(status_code=303, cookies={manage.auth.COOKIE: "sample"})

        def close(self):
            events.append("close")

    monkeypatch.setattr(manage, "subprocess", SimpleNamespace(
        Popen=Process, DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(manage, "_RehearsalTransport", lambda **kwargs: None)
    monkeypatch.setattr(manage, "httpx", SimpleNamespace(Client=lambda **kwargs: Client(), HTTPError=httpx.HTTPError))
    capsys.readouterr()
    assert manage.rehearsal(copy, env.db_path) == (0 if available else 1)
    assert json.loads(capsys.readouterr().out)["stage"] == ("done" if available else "startup")
    assert manage.last_rehearsal(base) == {"ok": available, "at": T0}
    assert events == ["close", "terminate", ("wait", 10), *([] if available else ["kill", ("wait", None)]), "exit"]
    assert not scratch[0].exists() and copy.read_bytes() == original


@pytest.mark.integration
@pytest.mark.skipif(sys.platform != "linux", reason="Uvicorn Unix socket requires Linux here")
@pytest.mark.timeout(60)
def test_restore_rehearsal_reaches_done_on_a_synthetic_backup(base, env, monkeypatch, capsys):
    add_rows(base, tokens=0, files=())
    copy = backup_of(base, env, monkeypatch)
    capsys.readouterr()
    key = state.CFG.data_key
    monkeypatch.setenv("STUDIO_DATA_KEY", key.decode() if isinstance(key, bytes) else key)
    assert manage.rehearsal(copy) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True, "stage": "done",
                                                 "schema_from": db.VERSION, "schema_to": db.VERSION}


def test_admin_storage_shows_the_last_check(studio, check, monkeypatch):
    make_user(studio, "owner", is_admin=True); signin(studio, "owner")
    assert studio.c.get("/api/admin/storage").json()["check"] is None
    monkeypatch.setattr(manage, "verify_backup", lambda path=None: {"ok": False, "problems": ["x"], "at": 5.0})
    studio.c.post("/api/admin/backup-check")
    wait_done(studio)
    for _ in range(200):                                  # запись — колбэком на цикле событий службы
        found = studio.c.get("/api/admin/storage").json()["check"]
        if found:
            break
        time.sleep(0.01)
    assert found == {"ok": False, "skipped": False, "problems": 1, "at": clock.NOW(), "backup_at": 5.0, "age": 0}
    assert manage.last_check(state.DB)["notified"] is True             # из панели — не уведомлять


def test_verify_rejects_broken_foreign_keys(base, env, monkeypatch):
    add_rows(base, tokens=0, files=())
    copy = backup_of(base, env, monkeypatch)
    with closing(sqlite3.connect(copy)) as conn:
        conn.execute("INSERT INTO access_group_members(group_id,user_id) VALUES (-1,-1)")
        conn.commit()
    result = manage.verify_backup(copy)
    assert result["integrity"] == "ok" and not result["ok"]
    assert result["foreign_key_violations"] == 2
