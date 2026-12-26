"""Команды хоста. `python manage.py create-admin` — первый администратор (логин и пароль — из vault);
`python manage.py backup` — копия базы на шару (таймер deploy/studio-backup.timer, раз в сутки).

Значения — только из stdin строками KEY=VALUE: аргументы видны в списке процессов и в истории
оболочки. Обязательны STUDIO_ADMIN_LOGIN и STUDIO_ADMIN_PASSWORD. Для новой учётки нужна
STUDIO_ADMIN_EMAIL. Повтор с тем же паролем сохраняет сессии; новый
пароль заменяет хеш и закрывает все сессии администратора. Пароль в вывод не попадает.
Адреса сервисов, подключения и модели администратор настраивает в веб-интерфейсе.

backup — согласованная копия SQLite (`Connection.backup`, служба при этом работает) сначала во
временный файл рядом с базой (локальный диск: SQLite на CIFS не работает), затем копией байтов
на шару под временным именем и `os.replace` в `$STUDIO_MEDIA_DIR/backup/studio-YYYYMMDD.db`
(дата — UTC). Дневные и предмиграционные снимки делят два места; при наличии обоих видов
сохраняется последний снимок каждого. Ротация начинается после проверки и публикации новой копии.
Создание и ротация одной базы сериализованы локальной блокировкой. Итог попытки записывается
отдельно от проверки, чтобы отказ записи на шару был виден даже при наличии прежней копии.

verify-backup [ПУТЬ] — поднимется ли студия из копии (без пути — из новейшей): verify_backup на
временной копии в tmp_dir, рабочая база не открывается. Итог — JSON в stdout; код 0 — проверка
успешна или пропущена (см. ok и skipped), 1 — копия не прошла, 2 — копии нет или неверный вызов.
Та же функция — у панели (admin.py, «Проверить копию»).
Без пути краткий итог (check_summary: флаг, число проблем, время) ложится в рабочую базу — `settings`
CHECK_KEY: его показывает панель, а провал служба сообщает администраторам (admin.notify_failed_check).
Ночной юнит копии зовёт verify-backup сразу после backup.

set-email — недостающая почта учётки; recover-email — замена почты, выключение кодов входа и/или сброс приложения-аутентификатора учётки, у
которой нет доступа к ящику или сломан SMTP (recover_email). Обе читают значения из stdin, выводят только id.
"""
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager, suppress
from functools import wraps
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from cryptography.fernet import Fernet, InvalidToken
import httpx

import auth
import clock
import config
import db
import security
import state

USAGE = ("использование: manage.py create-admin < файл со строками KEY=VALUE | manage.py backup"
         " | manage.py verify-backup [ПУТЬ] | manage.py migration-backup | manage.py rehearse-restore ПУТЬ [--record]"
         " | manage.py rotate-data-key НОВАЯ_КОПИЯ < KEY=VALUE"
         " | manage.py reconcile-media ПУТЬ [--list]"
         " | manage.py set-email < KEY=VALUE | manage.py recover-email < KEY=VALUE")
BACKUP_GLOB = "studio-????????.db"          # копии в $STUDIO_MEDIA_DIR/backup; их возраст видит панель (admin.py)
MIGRATION_NAME = re.compile(r"schema-\d+-(\d{8}T\d{6}Z)-[0-9a-f]{12}\.db")
COPY_KEY = "backup_copy"
VERIFY_FILES_SEC = 600                      # verify_backup: дольше файлы не проверяются — «проверено N из M»
#: verify_backup: свободного места в tmp_dir (диск рабочей базы) — копия плюс столько (или 10 % копии)
VERIFY_RESERVE = 256 << 20
CHECK_KEY = "backup_check"                  # settings: итог последней проверки новейшей копии (check_summary)
_ENCRYPTED_COLUMNS = (
    ("studio_cli", "ключ Studio CLI", (("studio_cli", "token_enc"),)),
    ("tokens", "токены подключений", (("connections", "token_enc"),)),
    ("exa_keys", "ключи Exa", (("users", "exa_key"),)),
    ("shares", "ссылки «Поделиться»", (("chat_shares", "token_enc"), ("chat_shares", "sealed"),
                                     ("chat_shares", "label"))),
    ("owui", "учётки Open WebUI", (("owui_accounts", "who_enc"), ("owui_accounts", "secret_enc"))),
    ("smtp", "настройки SMTP", (("settings", "value", "key = 'smtp'"),)),
    ("ldap", "настройки LDAP", (("settings", "value", "key = 'ldap'"),)),
    ("media_proxy", "прокси загрузок Медиа", (("settings", "value", "key = 'media_download_proxy' OR key GLOB 'youtube_cookies:[0-9]*'"),
                                            ("users", "media_download_proxy_enc"))),
    ("mcp", "настройки MCP", (("mcp_servers", "secret_enc"),)),
    ("yandex_disk", "учётки Яндекс Диска", (("yandex_disk_connections", "secret_enc"),
                                          ("yandex_disk_accounts", "secret_enc"))),
    ("memory", "личная память чата", (("user_memory", "text_enc"),)),
    ("totp", "секреты TOTP", (("users", "totp_secret", "length(totp_secret) > 0"),)),
    ("project_memory", "память проектов", (("chat_project_memory", "text_enc", "length(text_enc) > 0"),)),
    ("mirrors", "сведения о зеркалах", (("project_mirrors", "location"), ("project_mirrors", "baseline"),
                                      ("mirror_copies", "location"), ("mirror_copies", "held"),
                                      ("mirror_copies", "file_revisions"),
                                      ("mirror_groups", "exclude", "exclude IS NOT NULL AND exclude_patterns IS NULL"),
                                      ("mirror_groups", "exclude_patterns"), ("mirror_pairs", "state_a"), ("mirror_pairs", "state_b"))),
    ("cleaner", "токены Cleaner", (("cleaner_contexts", "token_enc"), ("cleaner_deletions", "token_enc"),
                                  ("cleaner_manual_access", "token_enc"))),
    ("cleaner_gateway", "настройки шлюза Cleaner", (("settings", "value", "key = 'cleaner_gateway'"),)),
    ("file_links", "данные файловых ссылок", (("file_links", "path_enc"), ("file_links", "name_enc"),
                                           ("file_links", "content_digest"), ("project_links", "token_enc"))),
    ("knowledge_files", "документы базы знаний", (("kb_originals", "original"), ("kb_originals", "secrets"))),
    ("notifications", "ключи уведомлений", (("settings", "value", "key = 'vapid'"), ("ntfy_devices", "token_enc"),
                                          ("ntfy_settings", "token_enc"))),
    # chat_pending.RESOLVE стирает payload и view. У открытой паузы payload всегда обязателен.
    ("pending", "приостановленные ходы", (("chat_pending", "payload", "resolved IS NULL OR payload <> ''"),
                                        ("chat_pending", "view", "length(view) > 0"))),
    ("derivation", "ключ производных идентификаторов", (("settings", "value", f"key = '{security.DERIVATION_SEED_KEY}'"),)),
)


def _encrypted_where(column, condition=None):
    return condition or f"{column} IS NOT NULL"


ENCRYPTED_BACKUP_FIELDS = tuple(
    (name, label, " UNION ALL ".join(f"SELECT {column} FROM {table} WHERE {_encrypted_where(column, *condition)}"
                                      for table, column, *condition in columns))
    for name, label, columns in _ENCRYPTED_COLUMNS
)


def read_pairs(text: str) -> dict[str, str]:
    pairs = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        pairs[key.strip()] = value
    return pairs


def create_admin(values: dict[str, str]) -> int:
    import email_accounts
    email = None
    if values.get("STUDIO_ADMIN_EMAIL"):
        try:
            email = email_accounts.email_address(values["STUDIO_ADMIN_EMAIL"])
        except ValueError:
            print("нужен корректный STUDIO_ADMIN_EMAIL", file=sys.stderr)
            return 2
    login = values.get("STUDIO_ADMIN_LOGIN", "").strip().lower()
    password = values.get("STUDIO_ADMIN_PASSWORD", "")
    if not login or not password:
        print("нужны STUDIO_ADMIN_LOGIN и STUDIO_ADMIN_PASSWORD", file=sys.stderr)
        return 2
    if not re.fullmatch(auth.LOGIN_RE, login):
        print(f"логин должен подходить под {auth.LOGIN_RE}", file=sys.stderr)
        return 2
    if len(password) < security.PASSWORD_MIN:
        print(f"пароль короче {security.PASSWORD_MIN} символов", file=sys.stderr)
        return 2
    try:
        cfg = config.load()
    except RuntimeError as e:
        print(e, file=sys.stderr)
        return 2
    conn = db.connect(cfg.db_path)
    try:
        db.migrate(conn)
        return _ensure_admin(conn, login, password, email)
    finally:
        conn.close()


def set_email(values: dict[str, str]) -> int:
    """Оператор привязывает недостающую почту без смены пароля и отключения устройств."""
    import email_accounts
    login = values.get("STUDIO_ACCOUNT_LOGIN", "").strip().lower()
    try:
        email = email_accounts.email_address(values.get("STUDIO_ACCOUNT_EMAIL", ""))
        cfg = config.load()
    except (ValueError, RuntimeError):
        print("нужны корректные STUDIO_ACCOUNT_LOGIN, STUDIO_ACCOUNT_EMAIL и конфигурация", file=sys.stderr)
        return 2
    if not re.fullmatch(auth.LOGIN_RE, login) or not cfg.db_path.is_file():
        print("учётка или база не найдена", file=sys.stderr)
        return 2
    conn = db.connect(cfg.db_path)
    try:
        db.migrate(conn)
        row = conn.execute("SELECT id,email FROM users WHERE login=?", (login,)).fetchone()
        if row is None or (row["email"] is not None and row["email"] != email):
            print("учётка не найдена или почта уже задана; используйте настройки", file=sys.stderr)
            return 2
        try:
            changed = conn.execute("UPDATE users SET email=? WHERE id=? AND (email IS NULL OR email=?)",
                                    (email, row["id"], email)).rowcount
            if not changed:
                print("почта уже изменена; используйте настройки", file=sys.stderr)
                return 2
        except sqlite3.IntegrityError:
            print("почта уже используется", file=sys.stderr)
            return 2
        print(f"пользователь {row['id']}: почта сохранена")
        return 0
    finally:
        conn.close()


def recover_email(values: dict[str, str]) -> int:
    """Учётка без доступа к ящику или при сломанном SMTP: оператор заменяет почту (STUDIO_ACCOUNT_EMAIL) и/или
    выключает коды входа (STUDIO_EMAIL_CODES=off). Почтовые токены учётки удаляются, её веб-сеансы закрываются,
    в журнал безопасности учётки — событие с подробностью `operator`. В панель не вынесено: коды защищают учётку
    и от сброса пароля администратором."""
    import email_accounts
    import security_log
    login = values.get("STUDIO_ACCOUNT_LOGIN", "").strip().lower()
    codes_off = values.get("STUDIO_EMAIL_CODES", "").strip().lower() == "off"
    # потерян телефон и резервные коды: сброса приложения в панели нет (как и кодов из письма) — только здесь
    totp_off = values.get("STUDIO_TOTP", "").strip().lower() == "off"
    try:
        email = (email_accounts.email_address(values["STUDIO_ACCOUNT_EMAIL"])
                 if values.get("STUDIO_ACCOUNT_EMAIL", "").strip() else None)
        cfg = config.load()
    except (ValueError, RuntimeError):
        print("нужны корректные STUDIO_ACCOUNT_LOGIN, STUDIO_ACCOUNT_EMAIL и конфигурация", file=sys.stderr)
        return 2
    if email is None and not codes_off and not totp_off:
        print("нужен STUDIO_ACCOUNT_EMAIL, STUDIO_EMAIL_CODES=off или STUDIO_TOTP=off", file=sys.stderr)
        return 2
    if not re.fullmatch(auth.LOGIN_RE, login) or not cfg.db_path.is_file():
        print("учётка или база не найдена", file=sys.stderr)
        return 2
    conn = db.connect(cfg.db_path)
    before, state.DB = state.DB, conn               # security_log и auth пишут через state.DB
    try:
        db.migrate(conn)
        row = conn.execute("SELECT id FROM users WHERE login=?", (login,)).fetchone()
        if row is None:
            print("учётка не найдена", file=sys.stderr)
            return 2
        uid = row["id"]
        conn.execute("BEGIN")
        try:
            if email is not None:
                conn.execute("UPDATE users SET email=? WHERE id=?", (email, uid))
                security_log.record(uid, "email_change", detail="operator")
            if codes_off:
                conn.execute("UPDATE users SET email_codes=0 WHERE id=?", (uid,))
                security_log.record(uid, "email_codes_off", detail="operator")
            if totp_off:
                conn.execute("UPDATE users SET totp_secret=NULL, totp_step=0 WHERE id=?", (uid,))
                conn.execute("DELETE FROM totp_backup WHERE user_id=?", (uid,))
                security_log.record(uid, "totp_reset", detail="operator")
            conn.execute("DELETE FROM email_tokens WHERE user_id=?", (uid,))
            auth.end_sessions(uid)
            conn.execute("COMMIT")
        except sqlite3.IntegrityError:
            conn.execute("ROLLBACK")
            print("почта уже используется", file=sys.stderr)
            return 2
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        done = ((["почта заменена"] if email is not None else []) + (["коды входа выключены"] if codes_off else [])
                + (["приложение-аутентификатор сброшено"] if totp_off else []))
        print(f"пользователь {uid}: {', '.join(done)}, сеансы закрыты")
        return 0
    finally:
        state.DB = before
        conn.close()


def _ensure_admin(conn, login: str, password: str, email: str | None = None) -> int:
    row = conn.execute("SELECT id, pw_hash, ldap_guid FROM users WHERE login = ?", (login,)).fetchone()
    if row is None:
        if not email:
            print("для первого администратора нужен STUDIO_ADMIN_EMAIL", file=sys.stderr)
            return 2
        try:
            conn.execute("INSERT INTO users(id, login, name, pw_hash, is_admin, created, email, theme)"
                         " VALUES (?, ?, ?, ?, 1, ?, ?, ?)", (db.next_user_id(conn), login, login,
                                                           security.hash_password(password), clock.NOW(), email,
                                                           db.DEFAULT_THEME))
        except sqlite3.IntegrityError:
            print("логин или почта уже используются", file=sys.stderr)
            return 2
        print(f"администратор {login}: создан")
        return 0
    if row["ldap_guid"] is not None:
        print("выберите отдельный логин локального администратора: эта учётка связана с LDAP", file=sys.stderr)
        return 2
    changed = not security.verify_password(password, row["pw_hash"])
    conn.execute("BEGIN")
    try:
        if not conn.execute("UPDATE users SET is_admin=1, disabled=0 WHERE id=? AND ldap_guid IS NULL",
                            (row["id"],)).rowcount:
            conn.execute("ROLLBACK")
            return 2
        if changed:
            conn.execute("UPDATE users SET pw_hash = ? WHERE id = ?", (security.hash_password(password), row["id"]))
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    print(f"администратор {login}: " + ("пароль сменён, сессии закрыты" if changed else "уже есть, пароль прежний"))
    return 0


def private_backup(fn):
    @wraps(fn)
    def protected(*args, **kwargs):
        previous = os.umask(0o077)
        try:
            return fn(*args, **kwargs)
        finally:
            os.umask(previous)
    return protected


@private_backup
def backup() -> int:
    try:
        cfg = config.load()
    except RuntimeError as e:
        print(e, file=sys.stderr)
        return 2
    if not cfg.db_path.is_file():   # sqlite3.connect завёл бы пустую базу
        print(f"нет базы {cfg.db_path}", file=sys.stderr)
        return 2
    try:
        with _backup_lock(cfg):
            result = _copy_backup(cfg)
            try:
                with closing(sqlite3.connect(cfg.db_path, isolation_level=None)) as conn:
                    _record_result(conn, COPY_KEY, {"ok": result == 0, "at": clock.NOW(), "notified": result == 0})
            except sqlite3.Error as e:
                print(f"итог копирования не записан в базу ({type(e).__name__})", file=sys.stderr)
            return result
    except sqlite3.Error as e:
        print(f"не удалось взять блокировку копии ({type(e).__name__})", file=sys.stderr)
        return 1


@contextmanager
def _backup_lock(cfg: config.Config):
    # Отдельный файл на локальном диске: блокировка не мешает писать рабочую базу.
    lock_path = cfg.db_path.with_name(f".{cfg.db_path.name}.backup-lock")
    with closing(sqlite3.connect(lock_path, timeout=1800)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        yield


def _backup_folder(cfg: config.Config) -> Path:
    folder = cfg.media_dir / "backup"
    if os.environ.get("STUDIO_BACKUP_MOUNT") == "1":
        fs = subprocess.run(["findmnt", "-n", "-o", "FSTYPE", "--mountpoint", str(folder)],
                            capture_output=True, text=True)
        if fs.returncode or fs.stdout.strip() != "cifs":
            raise OSError("backup CIFS mount unavailable")
    return folder


def _publish_backup(local: Path, target: Path) -> None:
    with closing(sqlite3.connect(local.as_uri() + "?mode=ro", uri=True)) as copy:
        if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise sqlite3.DatabaseError("backup integrity check failed")
    target.parent.mkdir(mode=0o700, exist_ok=True)
    with suppress(OSError):
        target.parent.chmod(0o700)
    staged = target.with_name(f".{target.name}.part")
    try:
        shutil.copyfile(local, staged)
        with suppress(OSError):
            staged.chmod(0o600)
        with local.open("rb") as original, staged.open("r+b") as published:
            os.fsync(published.fileno())
            if hashlib.file_digest(original, "sha256").digest() != hashlib.file_digest(published, "sha256").digest():
                raise OSError("backup differs from the verified local snapshot")
        os.replace(staged, target)
    finally:
        staged.unlink(missing_ok=True)


def _rotate_backups(folder: Path, published: Path) -> None:
    daily = sorted(p for p in folder.iterdir() if re.fullmatch(r"studio-\d{8}\.db", p.name))
    try:
        migration_paths = list((folder / "migrations").iterdir())
    except FileNotFoundError:  # Предмиграционных снимков может ещё не быть.
        migration_paths = []
    migrations = sorted((match[1], p == published, p) for p in migration_paths
                        if (match := MIGRATION_NAME.fullmatch(p.name)))
    daily_keep = 1 if migrations else 2
    migration_keep = 1 if daily else 2
    for stale in daily[:-daily_keep] + [path for _, _, path in migrations[:-migration_keep]]:
        stale.unlink()


def _copy_backup(cfg: config.Config) -> int:
    day = datetime.fromtimestamp(clock.NOW(), timezone.utc)
    name = f"studio-{day:%Y%m%d}.db"
    local = cfg.db_path.with_name(f".{name}.part")
    try:
        folder = _backup_folder(cfg)
        # и снимки убитых запусков прежних суток: запуски сериализованы блокировкой, чужого живого снимка нет
        for old in cfg.db_path.parent.glob(".studio-????????.db.part"):
            old.unlink(missing_ok=True)
        with closing(sqlite3.connect(cfg.db_path)) as src, closing(sqlite3.connect(local)) as dst:
            src.backup(dst)
            # копия — один файл без -wal/-shm: открывать её с шары и переносить проще
            dst.execute("PRAGMA journal_mode=DELETE")
        _publish_backup(local, folder / name)
    except (OSError, sqlite3.Error) as e:
        print(f"копия базы не сделана ({type(e).__name__})", file=sys.stderr)
        return 1
    finally:
        try:
            local.unlink(missing_ok=True)
        except OSError as e:
            print(f"локальный снимок не убран ({type(e).__name__})", file=sys.stderr)
    print(f"копия базы: {name}")
    try:
        _rotate_backups(folder, folder / name)
        for old in folder.glob(".studio-????????.db.part"):
            old.unlink()
    except OSError as e:
        print(f"старые копии не убраны ({type(e).__name__})", file=sys.stderr)
        return 1
    return 0


@private_backup
def migration_backup(cfg: config.Config) -> int:
    """Publish a checked pre-migration snapshot before allowing a schema change."""
    if not cfg.db_path.exists():
        return 0
    with _backup_lock(cfg), closing(sqlite3.connect(cfg.db_path.as_uri() + "?mode=ro", uri=True)) as src:
        previous = src.execute("PRAGMA user_version").fetchone()[0]
        if previous == db.VERSION:
            return 0
        if previous > db.VERSION:
            print("migration backup: database schema is newer than the image", file=sys.stderr)
            return 1
        folder = _backup_folder(cfg)
        folder.mkdir(mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".studio-migration-", dir=cfg.db_path.parent) as temp:
            local = Path(temp) / "snapshot.db"
            with closing(sqlite3.connect(local)) as dst:
                src.backup(dst)
                dst.execute("PRAGMA journal_mode=DELETE")
                if dst.execute("PRAGMA user_version").fetchone()[0] != previous:
                    raise sqlite3.DatabaseError("schema changed during backup")
            now = datetime.fromtimestamp(clock.NOW(), timezone.utc)
            name = f"schema-{previous}-{now:%Y%m%dT%H%M%SZ}-{secrets.token_hex(6)}.db"
            target = folder / "migrations" / name
            _publish_backup(local, target)
        _rotate_backups(folder, target)
        for stale in (folder / "migrations").glob(".schema-*.db.part"):
            if MIGRATION_NAME.fullmatch(stale.name[1:-5]):
                stale.unlink()
    print(f"migration backup: {name}")
    return 0


def _newest_backup(folder: Path) -> "Path | None":
    names = sorted(p.name for p in folder.glob(BACKUP_GLOB))
    return folder / names[-1] if names else None


def _check_copy(conn: sqlite3.Connection, cfg: config.Config, out: dict, *, check_media=True) -> None:
    """Шаги 2–5 verify_backup на временной копии; итог — в out, провалы — словами в out["problems"]."""
    problems = out["problems"]
    try:
        verdict = [row[0] for row in conn.execute("PRAGMA integrity_check")]
    except sqlite3.DatabaseError:
        verdict = []
    out["integrity"] = "ok" if verdict == ["ok"] else "broken"
    if verdict != ["ok"]:
        problems.append("копия повреждена или это не база SQLite")
        return
    out["schema_from"] = conn.execute("PRAGMA user_version").fetchone()[0]
    if out["schema_from"] < 1:                  # migrate налил бы в неё свежую схему и «прошёл»
        problems.append("копия пуста: схемы студии в ней нет")
        return
    if out["schema_from"] > db.VERSION:          # после отката на прежний код — штатно: пропуск, не провал
        out["skipped"] = True
        return
    try:
        db.migrate(conn)
    except sqlite3.Error:
        problems.append("шаги схемы к копии не применились")
        return
    out["schema_to"] = conn.execute("PRAGMA user_version").fetchone()[0]
    out["foreign_key_violations"] = sum(1 for _ in conn.execute("PRAGMA foreign_key_check"))
    if out["foreign_key_violations"]:
        problems.append(f"Нарушены связи в базе: {out['foreign_key_violations']}")
    out["users"] = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    if not out["users"]:
        problems.append("в копии нет ни одной учётки")
    key = Fernet(cfg.data_key)
    for name, words, sql in ENCRYPTED_BACKUP_FIELDS:
        count = out[name]
        for (blob,) in conn.execute(sql):
            try:
                key.decrypt(blob.encode("utf-8") if isinstance(blob, str) else blob).decode("utf-8")
                count["ok"] += 1
            except (InvalidToken, TypeError, UnicodeError):
                count["failed"] += 1
        if count["failed"]:
            problems.append(f"{words} не расшифрованы: {count['failed']} из "
                            f"{count['ok'] + count['failed']} — проверьте данные копии и STUDIO_DATA_KEY")
    if not check_media:
        return
    files = out["files"]
    rows = conn.execute("SELECT rel_path, size FROM media").fetchall()
    files["total"] = len(rows)
    try:
        cfg.media_dir.stat()
    except OSError:
        files["state"] = "down"
        problems.append("шара недоступна: файлы не проверены")
        return
    start = clock.NOW()                          # срок — на файлы: копия, integrity_check и migrate — не в счёт
    for rel, expected_size in rows:
        if clock.NOW() - start > VERIFY_FILES_SEC:
            files["state"] = "partial"
            return
        try:
            info = (cfg.media_dir / rel).stat()
            if stat.S_ISREG(info.st_mode) and info.st_size == expected_size:
                files["present"] += 1
            else:
                files["mismatched"] += 1
        except FileNotFoundError:
            files["missing"] += 1
        except OSError:
            files["state"] = "down"
            problems.append("шара перестала отвечать: файлы проверены не все")
            return
        files["checked"] += 1
    files["state"] = "ok"


def _rotation_snapshot(source: Path, target: Path) -> None:
    with (closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as old,
          closing(sqlite3.connect(target)) as new):
        old.backup(new)
        new.execute("PRAGMA journal_mode=DELETE")


def _rotated_copy(conn: sqlite3.Connection, cfg: config.Config, new_key: str) -> None:
    import cleaner_route
    import mcp_sources

    before, after = Fernet(cfg.data_key), Fernet(new_key)

    def rotate(blob):
        raw = before.decrypt(blob.encode("ascii") if isinstance(blob, str) else blob)
        raw.decode("utf-8")
        changed = after.encrypt(raw)
        return changed.decode("ascii") if isinstance(blob, str) else changed

    conn.create_function("rotate_fernet", 1, rotate)
    conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] != db.VERSION:
            raise ValueError("rotation requires the current schema")
        stored = conn.execute("SELECT id, secret_enc FROM mcp_servers").fetchall()
        pattern = mcp_sources.STAMP_ALIAS_PREFIX + "*"
        aliases = dict(conn.execute("SELECT key, value FROM settings WHERE key GLOB ?", (pattern,)).fetchall())
        conn.execute("DELETE FROM settings WHERE key GLOB ?", (pattern,))
        for _, _, columns in _ENCRYPTED_COLUMNS:
            for table, column, *condition in columns:
                where = _encrypted_where(column, *condition)
                conn.execute(f"UPDATE {table} SET {column} = rotate_fernet({column}) WHERE {where}")
        after_mcp = dict(conn.execute("SELECT id, secret_enc FROM mcp_servers").fetchall())
        for sid, old_secret in stored:
            old_stamp = mcp_sources.cipher_stamp(old_secret)
            new_stamp = mcp_sources.cipher_stamp(after_mcp[sid])
            original = aliases.get(mcp_sources.STAMP_ALIAS_PREFIX + old_stamp, old_stamp)
            conn.execute("INSERT INTO settings(key, value) VALUES(?, ?)", (mcp_sources.STAMP_ALIAS_PREFIX + new_stamp, original))
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)",
                     (security.DERIVATION_SEED_KEY, after.encrypt(cfg.data_key.encode("ascii"))))
        cleaner = conn.execute("SELECT value FROM settings WHERE key = ?", (cleaner_route.SETTINGS_KEY,)).fetchone()
        if cleaner is not None:
            blob = cleaner[0].encode("ascii") if isinstance(cleaner[0], str) else cleaner[0]
            settings = json.loads(after.decrypt(blob))
            if not isinstance(settings, dict):
                raise ValueError("invalid Cleaner settings")
            policy = cleaner_route._policy_value(blob, {"forced": settings.get("forced", False), "web": settings.get("web", False)})
            conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (cleaner_route.POLICY_KEY, policy))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def rotate_data_key(target: Path, values: dict[str, str]) -> int:
    """Export an original backup and a verified rotated candidate without modifying the installed pair."""
    import media_spool

    target = target.absolute()
    backup = target.with_name(target.name + ".before")
    new_key = values.get("STUDIO_NEW_DATA_KEY", "")
    try:
        cfg = config.load()
        Fernet(new_key)
        same_key = base64.urlsafe_b64decode(new_key) == base64.urlsafe_b64decode(cfg.data_key)
        if same_key or not cfg.db_path.is_file() or target.exists() or backup.exists():
            raise ValueError("source or target unavailable")
        spool = media_spool.root()
        if spool is not None and any(media_spool.status(path).get("state") in (media_spool.ACTIVE | media_spool.INTERRUPTED)
                                     and media_spool.read(path / "job.json", {}).get("proxy_sealed")
                                     for path in media_spool.jobs(spool)):
            print("Завершите или удалите прерванные задания «Медиа» с разовым прокси перед ротацией", file=sys.stderr)
            return 2
    except (ValueError, RuntimeError, OSError):
        print("Проверьте исходную базу, новый ключ STUDIO_NEW_DATA_KEY и свободный путь для копий", file=sys.stderr)
        return 2

    try:
        with tempfile.TemporaryDirectory(prefix=".studio-rotate-", dir=target.parent) as directory:
            original, candidate = Path(directory) / "original.db", Path(directory) / "candidate.db"
            _rotation_snapshot(cfg.db_path, original)
            _rotation_snapshot(original, candidate)
            with closing(db.connect(candidate)) as conn:
                _rotated_copy(conn, cfg, new_key)
                report = {"problems": [], **{name: {"ok": 0, "failed": 0} for name, _, _ in ENCRYPTED_BACKUP_FIELDS}}
                _check_copy(conn, replace(cfg, data_key=new_key), report, check_media=False)
                if report["problems"]:
                    raise ValueError("verification failed")
                conn.execute("PRAGMA journal_mode=DELETE")
            for database in (original, candidate):
                database.chmod(0o600)
                with database.open("rb+") as stream:
                    os.fsync(stream.fileno())
            os.link(original, backup)
            os.link(candidate, target)
    except (OSError, sqlite3.Error, ValueError, TypeError, InvalidToken):
        print("Ротация не выполнена. Проверьте схему, ключ, целостность базы и свободное место", file=sys.stderr)
        return 1
    print("Проверенная копия и резервная копия исходной базы готовы")
    return 0


def verify_backup(path: "str | Path | None" = None) -> dict:
    """Поднимется ли студия из копии базы: без пути — новейшая `backup/<BACKUP_GLOB>` на шаре. Копия
    копируется файлом `verify-<случайное>.db` в tmp_dir (локальный диск; файл, а не каталог: каталог
    уронил бы audio.clean_tmp при старте; свободно меньше копии с запасом VERIFY_RESERVE или 10 % — не
    копируется) и там проверяется: целостность, схема (1…db.VERSION, шаги db.STEPS проходят), учётки,
    зашифрованные данные и настройки текущим STUDIO_DATA_KEY, файлы на шаре (`stat`, не дольше VERIFY_FILES_SEC от начала их
    обхода). Рабочую базу не открывает, шару только читает; временная копия удаляется. Схема копии новее
    db.VERSION (после отката на прежний код) — `skipped`: не `ok`, но и не провал (без тревоги, код 0).
    Итог — только числа и слова, без путей, логинов и имён: его видит панель (state.CFG — из службы
    или из main)."""
    cfg, start = state.CFG, clock.NOW()
    out = {"backup": None, "at": None, "size": None, "integrity": None, "schema_from": None, "schema_to": None,
           "users": None, **{name: {"ok": 0, "failed": 0} for name, _, _ in ENCRYPTED_BACKUP_FIELDS},
           "files": {"state": "skipped", "present": 0, "missing": 0, "mismatched": 0, "checked": 0, "total": 0},
           "ok": False, "skipped": False, "took": 0, "problems": []}
    try:
        source = Path(path) if path else _newest_backup(_backup_folder(cfg))
        # stat — в том же try: между is_file и stat копию убирает уборка backup() или мигает шара
        info = source.stat() if source is not None and source.is_file() else None
    except OSError:
        info = None
    if info is None:
        out["problems"].append("копии базы нет" if path else "копий базы нет (или шара недоступна)")
        return out
    out.update(backup=source.name, at=info.st_mtime, size=info.st_size)
    cfg.tmp_dir.mkdir(parents=True, exist_ok=True)
    # tmp_dir — на диске рабочей базы: копия, забившая его до ENOSPC, уронила бы запись студии до уборки
    if shutil.disk_usage(cfg.tmp_dir).free < info.st_size + max(VERIFY_RESERVE, info.st_size // 10):
        out["problems"].append("мало места на диске базы: копию проверить негде")
        out["took"] = round(clock.NOW() - start, 1)
        return out
    tmp = cfg.tmp_dir / f"verify-{secrets.token_hex(8)}.db"
    try:
        shutil.copyfile(source, tmp)
        conn = sqlite3.connect(tmp, isolation_level=None)
        try:
            _check_copy(conn, cfg, out)
        finally:
            conn.close()
    except (OSError, sqlite3.Error) as e:
        out["problems"].append(f"копию не удалось прочитать ({type(e).__name__})")
    finally:
        for extra in ("", "-journal", "-wal", "-shm"):
            Path(f"{tmp}{extra}").unlink(missing_ok=True)
    out["ok"] = not out["problems"] and not out["skipped"]
    out["took"] = round(clock.NOW() - start, 1)
    return out


def check_summary(out: dict, *, notified: bool) -> dict:
    """Краткий итог verify_backup для `settings`: без путей, имён и слов — флаг, число проблем, время
    проверки и время копии (None — копии нет). notified — о провале уже знают (проверка из панели);
    пропуск (`skipped`) — не провал, уведомлять не о чем."""
    skipped = bool(out.get("skipped"))
    details = {}
    if "files" in out:
        details["database_ok"] = bool(out.get("schema_to") and not out.get("foreign_key_violations")
                                       and out.get("users") and not any(out.get(k, {}).get("failed")
                                                                        for k, _, _ in ENCRYPTED_BACKUP_FIELDS))
        details["files"] = {key: out["files"][key] for key in ("state", "checked", "total", "missing", "mismatched")}
    return {**details, "ok": bool(out["ok"]), "skipped": skipped, "problems": len(out["problems"]), "at": clock.NOW(),
            "backup_at": out.get("at"), "notified": bool(out["ok"] or skipped or notified)}


def record_check(conn: sqlite3.Connection, out: dict, *, notified: bool = False) -> None:
    _record_result(conn, CHECK_KEY, check_summary(out, notified=notified))


def _record_result(conn: sqlite3.Connection, key: str, result: dict) -> None:
    conn.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, json.dumps(result)))


def last_check(conn: sqlite3.Connection) -> "dict | None":
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (CHECK_KEY,)).fetchone()
    return json.loads(row[0]) if row else None


def last_copy(conn: sqlite3.Connection) -> "dict | None":
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (COPY_KEY,)).fetchone()
    return json.loads(row[0]) if row else None


def verify_command(argv: list[str]) -> int:
    """verify-backup [ПУТЬ]: итог JSON в stdout; 0 — поднимается (или пропуск: копия новее кода), 1 — нет,
    2 — копии нет. Без пути
    (новейшая копия, ночной юнит) краткий итог — в рабочую базу; не записался — только предупреждение."""
    try:
        state.CFG = config.load()
    except RuntimeError as e:
        print(e, file=sys.stderr)
        return 2
    out = verify_backup(argv[0] if argv else None)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    if not argv and state.CFG.db_path.is_file():     # sqlite3.connect завёл бы пустую базу
        try:
            conn = db.connect(state.CFG.db_path)
            try:
                record_check(conn, out)
            finally:
                conn.close()
        except sqlite3.Error as e:
            print(f"итог проверки не записан в базу ({type(e).__name__})", file=sys.stderr)
    return 0 if out["ok"] or out["skipped"] else 2 if out["backup"] is None else 1


def reconcile_media(source: Path, folder: Path, *, list_paths=False) -> dict:
    """Compare a standalone SQLite backup with regular files in the user directories."""
    import media

    expected = set()
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        for uid, mid, relative, thumb in conn.execute("SELECT user_id, id, rel_path, has_thumb FROM media"):
            path = PurePosixPath(relative)
            if not path.parts or path.parts[0] != f"u{uid}" or ".." in path.parts or not media.HEX.fullmatch(mid):
                raise ValueError("invalid media path")
            expected.add(path.as_posix())
            if thumb:
                expected.add(media._thumb_of(path, mid).as_posix())

    def unreadable(error):
        raise error

    available = set()
    for user in folder.iterdir():
        if not re.fullmatch(r"u[0-9]+", user.name) or not stat.S_ISDIR(user.lstat().st_mode):
            continue
        for directory, _, names in os.walk(user, onerror=unreadable):
            for name in names:
                file = Path(directory) / name
                if stat.S_ISREG(file.lstat().st_mode):
                    available.add(file.relative_to(folder).as_posix())
    missing, extra = expected - available, available - expected
    result = {"expected": len(expected), "available": len(available), "missing": len(missing), "extra": len(extra)}
    if list_paths:
        result.update(missing_paths=sorted(missing), extra_paths=sorted(extra))
    return result


class _RehearsalTransport(httpx.HTTPTransport):
    """Keep the HTTPS origin and cookie handling in the client, speak HTTP on the Unix socket."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        request.url = url.copy_with(scheme="http")
        try:
            return super().handle_request(request)
        finally:
            request.url = url


def last_rehearsal(conn: sqlite3.Connection) -> dict | None:
    row = conn.execute("SELECT value FROM settings WHERE key = 'restore_rehearsal'").fetchone()
    return json.loads(row[0]) if row else None


def rehearsal(source: Path, record: Path | None = None) -> int:
    """Run the image over an isolated copy with a temporary account and file."""
    meta = {"ok": False, "stage": "key"}
    try:
        key = os.environ.get("STUDIO_DATA_KEY", "")
        Fernet(key)
        meta["stage"] = "copy"
        with tempfile.TemporaryDirectory(prefix="studio-rehearsal-") as directory:
            root = Path(directory)
            size = source.stat().st_size
            if shutil.disk_usage(root).free < size + max(VERIFY_RESERVE, size // 10):
                meta["stage"] = "space"
                return 1
            copy, media_dir, sock = root / "studio.db", root / "media", root / "web.sock"
            media_dir.mkdir()
            (root / "tmp").mkdir()
            shutil.copyfile(source, copy)
            origin = "https://studio.example.com"
            cfg = config.Config(key, copy, media_dir, origin)
            report = {"problems": [], **{name: {"ok": 0, "failed": 0} for name, _, _ in ENCRYPTED_BACKUP_FIELDS}}
            login, password, file_id = secrets.token_hex(12), secrets.token_urlsafe(24), secrets.token_hex(16)
            with closing(db.connect(copy)) as conn:
                _check_copy(conn, cfg, report, check_media=False)
                meta.update(schema_from=report.get("schema_from"), schema_to=report.get("schema_to"))
                if any(report[name]["failed"] for name, _, _ in ENCRYPTED_BACKUP_FIELDS):
                    meta["stage"] = "key"
                    return 1
                if report.get("skipped") or report["problems"]:
                    meta["stage"] = "schema"
                    return 1
                uid = db.next_user_id(conn)
                conn.execute("INSERT INTO users(id, login, name, pw_hash, created, email) VALUES (?, ?, ?, ?, ?, ?)",
                             (uid, login, "Rehearsal", security.hash_password(password), clock.NOW(),
                              f"{login}@example.com"))
                payload = b"Studio rehearsal\n"
                (media_dir / "rehearsal.txt").write_bytes(payload)
                conn.execute("INSERT INTO media(id, user_id, rel_path, mime, size, has_thumb, download_name, created)"
                             " VALUES (?, ?, 'rehearsal.txt', 'text/plain', ?, 0, 'rehearsal.txt', ?)",
                             (file_id, uid, len(payload), clock.NOW()))
            env = {name: value for name, value in os.environ.items() if not name.startswith("STUDIO_")}
            env.update(STUDIO_DATA_KEY=key, STUDIO_DB=str(copy), STUDIO_MEDIA_DIR=str(media_dir), STUDIO_ORIGIN=origin,
                       STUDIO_REHEARSAL_CHILD="1")
            args = [sys.executable, "-m", "uvicorn", "main:app", "--app-dir", str(Path(__file__).parent),
                    "--uds", str(sock), "--no-access-log"]
            meta["stage"] = "startup"
            with subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as web:
                try:
                    with httpx.Client(base_url=origin, transport=_RehearsalTransport(uds=str(sock)),
                                      timeout=5, trust_env=False) as client:
                        deadline = time.monotonic() + 30
                        while web.poll() is None and time.monotonic() < deadline:
                            try:
                                if client.get("/health").json()["status"] == "ok":
                                    break
                            except (httpx.HTTPError, ValueError, KeyError):
                                time.sleep(0.1)
                        else:
                            return 1
                        meta["stage"] = "login"
                        response = client.post("/login", data={"login": login, "password": password},
                                               headers={"Origin": origin})
                        if response.status_code != 303 or auth.COOKIE not in response.cookies:
                            return 1
                        meta["stage"] = "file"
                        file = client.get(f"/api/media/{file_id}")
                        if file.status_code != 200 or file.content != payload:
                            return 1
                finally:
                    web.terminate()
                    try:
                        web.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        web.kill()
                        web.wait()
        meta.update(ok=True, stage="done")
        return 0
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, httpx.HTTPError):
        return 1
    finally:
        if record is not None:
            with closing(db.connect(record)) as conn:
                _record_result(conn, "restore_rehearsal", {"ok": meta["ok"], "at": clock.NOW()})
        print(json.dumps(meta))


def main(argv: list[str]) -> int:
    if argv == ["set-email"]:
        return set_email(read_pairs(sys.stdin.read()))
    if argv == ["recover-email"]:
        return recover_email(read_pairs(sys.stdin.read()))
    if argv == ["create-admin"]:
        return create_admin(read_pairs(sys.stdin.read()))
    if argv == ["backup"]:
        return backup()
    if argv == ["migration-backup"]:
        try:
            return migration_backup(config.load())
        except (OSError, sqlite3.Error, RuntimeError) as exc:
            print(f"migration backup failed ({type(exc).__name__})", file=sys.stderr)
            return 1
    if argv[:1] == ["verify-backup"] and len(argv) <= 2:
        return verify_command(argv[1:])
    if argv[:1] == ["rehearse-restore"] and len(argv) == 2:
        if argv[1] == "newest":
            folder = os.environ.get("STUDIO_MEDIA_DIR")
            if not folder:
                print("укажите каталог хранилища в STUDIO_MEDIA_DIR", file=sys.stderr)
                return 2
            source = _newest_backup(Path(folder) / "backup")
            return rehearsal(source) if source is not None else 1
        return rehearsal(Path(argv[1]))
    if len(argv) == 2 and argv[0] == "record-rehearsal" and argv[1] in {"ok", "failed"}:
        with closing(db.connect(config.load().db_path)) as conn:
            _record_result(conn, "restore_rehearsal", {"ok": argv[1] == "ok", "at": clock.NOW()})
        return 0
    if argv[:1] == ["rehearse-restore"] and len(argv) == 3 and argv[2] == "--record":
        cfg = config.load()
        source = _newest_backup(cfg.media_dir / "backup") if argv[1] == "newest" else Path(argv[1])
        destination = cfg.db_path
        if source is None or not source.is_file() or not destination.is_file() or source.samefile(destination):
            print("rehearsal requires a backup separate from STUDIO_DB", file=sys.stderr)
            return 1
        return rehearsal(source, record=destination)
    if argv[:1] == ["rotate-data-key"] and len(argv) == 2:
        return rotate_data_key(Path(argv[1]), read_pairs(sys.stdin.read()))
    if argv[:1] == ["reconcile-media"] and (len(argv) == 2 or (len(argv) == 3 and argv[2] == "--list")):
        folder = os.environ.get("STUDIO_MEDIA_DIR")
        if not folder:
            print("укажите каталог хранилища в STUDIO_MEDIA_DIR", file=sys.stderr)
            return 2
        try:
            report = reconcile_media(Path(argv[1]), Path(folder), list_paths=len(argv) == 3)
        except (OSError, sqlite3.Error, ValueError, TypeError):
            print("сверка медиа не выполнена: копия или хранилище недоступны либо повреждены", file=sys.stderr)
            return 1
        print(json.dumps(report, ensure_ascii=False))
        return 0
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
