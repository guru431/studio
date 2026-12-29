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
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from functools import wraps
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
import httpx

import auth
import clock
import config
import db
import security
import state
from studio_native import core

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


ENCRYPTED_BACKUP_FIELDS, _ROTATION_UPDATES = core.backup_catalog(_ENCRYPTED_COLUMNS)
_BACKUP_NAMES = tuple(name for name, _, _ in ENCRYPTED_BACKUP_FIELDS)


def read_pairs(text: str) -> dict[str, str]:
    return core.management_pairs(text)


def create_admin(values: dict[str, str]) -> int:
    import email_accounts
    try:
        login, password, email = core.operator_admin_input(values, auth.LOGIN_RE, security.PASSWORD_MIN,
                                                           email_accounts.email_address)
        cfg = config.load()
    except (ValueError, RuntimeError) as e:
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
    try:
        path, login, email, _, _ = core.operator_email_input(
            values, False, auth.LOGIN_RE, email_accounts.email_address, config.load)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    conn = db.connect(path)
    try:
        db.migrate(conn)
        try:
            uid, issue = core.operator_email(conn, login, email)
            if issue:
                print(issue, file=sys.stderr)
                return 2
        except sqlite3.IntegrityError:
            print("почта уже используется", file=sys.stderr)
            return 2
        print(f"пользователь {uid}: почта сохранена")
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
    try:
        path, login, email, codes_off, totp_off = core.operator_email_input(
            values, True, auth.LOGIN_RE, email_accounts.email_address, config.load)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    conn = db.connect(path)
    before, state.DB = state.DB, conn               # security_log пишет через state.DB
    try:
        db.migrate(conn)
        row = core.operator_account_id(conn, login)
        if row is None:
            print("учётка не найдена", file=sys.stderr)
            return 2
        uid = row["id"]
        try:
            with core.WriteTransaction(conn, False, nested=False):
                done = core.operator_recover(conn, uid, email, codes_off, totp_off, security_log.record)
        except sqlite3.IntegrityError:
            print("почта уже используется", file=sys.stderr)
            return 2
        print(f"пользователь {uid}: {', '.join(done)}, сеансы закрыты")
        return 0
    finally:
        state.DB = before
        conn.close()


def _ensure_admin(conn, login: str, password: str, email: str | None = None) -> int:
    try:
        ok, message = core.operator_ensure_admin(conn, login, password, email, db, security, clock.NOW)
    except sqlite3.IntegrityError:
        print("логин или почта уже используются", file=sys.stderr)
        return 2
    if message:
        print(message, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 2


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
            core.snapshot_record_copy(cfg, COPY_KEY, result == 0, clock.NOW, sys.stderr)
            return result
    except sqlite3.Error as e:
        print(f"не удалось взять блокировку копии ({type(e).__name__})", file=sys.stderr)
        return 1


@contextmanager
def _backup_lock(cfg: config.Config):
    # Отдельный файл на локальном диске: блокировка не мешает писать рабочую базу.
    lock_path = cfg.db_path.with_name(f".{cfg.db_path.name}.backup-lock")
    with (closing(sqlite3.connect(lock_path, timeout=1800)) as lock,
          core.WriteTransaction(lock, True, nested=False)):
        yield


def _backup_folder(cfg: config.Config) -> Path:
    return core.snapshot_folder(cfg, os.environ.get("STUDIO_BACKUP_MOUNT") == "1", subprocess.run)


def _publish_backup(local: Path, target: Path) -> None:
    with closing(sqlite3.connect(local.as_uri() + "?mode=ro", uri=True)) as copy:
        core.database_integrity(copy)
    core.publish_snapshot(local, target, shutil.copyfile, os.replace)


def _rotate_backups(folder: Path, published: Path) -> None:
    core.retire_snapshots(folder, published, MIGRATION_NAME)


def _copy_backup(cfg: config.Config) -> int:
    day = datetime.fromtimestamp(clock.NOW(), timezone.utc)
    name = f"studio-{day:%Y%m%d}.db"
    return core.snapshot_daily(cfg, name, (_backup_folder, _publish_backup, _rotate_backups), sys.stdout, sys.stderr)


@private_backup
def migration_backup(cfg: config.Config) -> int:
    """Publish a checked pre-migration snapshot before allowing a schema change."""
    if not cfg.db_path.exists():
        return 0
    with _backup_lock(cfg), closing(sqlite3.connect(cfg.db_path.as_uri() + "?mode=ro", uri=True)) as src:
        previous = core.snapshot_schema(src)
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
                core.database_snapshot(src, dst, previous)
            now = datetime.fromtimestamp(clock.NOW(), timezone.utc)
            name = f"schema-{previous}-{now:%Y%m%dT%H%M%SZ}-{secrets.token_hex(6)}.db"
            target = folder / "migrations" / name
            _publish_backup(local, target)
        _rotate_backups(folder, target)
        core.snapshot_parts(folder / "migrations", False, MIGRATION_NAME)
    print(f"migration backup: {name}")
    return 0


def _newest_backup(folder: Path) -> "Path | None":
    _, name = core.snapshot_directory(folder, BACKUP_GLOB, True)
    return folder / name if name else None


def _check_copy(conn: sqlite3.Connection, cfg: config.Config, out: dict, *, check_media=True) -> None:
    """Шаги 2–5 verify_backup на временной копии; итог — в out, провалы — словами в out["problems"]."""
    media = (clock.NOW, VERIFY_FILES_SEC) if check_media else None
    core.verify_database(conn, cfg, out, (db.VERSION, db.migrate), ENCRYPTED_BACKUP_FIELDS, (Fernet, InvalidToken), media)


def _rotation_snapshot(source: Path, target: Path) -> None:
    with (closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as old,
          closing(sqlite3.connect(target)) as new):
        core.database_snapshot(old, new, None)


def _rotated_copy(conn: sqlite3.Connection, cfg: config.Config, new_key: str) -> None:
    import cleaner_route
    import mcp_sources

    before, after = Fernet(cfg.data_key), Fernet(new_key)

    conn.create_function("rotate_fernet", 1, core.RotationCipher(before, after))
    with core.WriteTransaction(conn, True, nested=False):
        core.rotate_database(conn, db.VERSION, _ROTATION_UPDATES, mcp_sources,
                             (security.DERIVATION_SEED_KEY, cfg.data_key), after, cleaner_route)


def rotate_data_key(target: Path, values: dict[str, str]) -> int:
    """Export an original backup and a verified rotated candidate without modifying the installed pair."""
    import media_spool

    target = target.absolute()
    backup = target.with_name(target.name + ".before")
    new_key = values.get("STUDIO_NEW_DATA_KEY", "")
    try:
        cfg = config.load()
        Fernet(new_key)
        if not core.operator_rotation_ready(cfg, target, backup, new_key, base64.urlsafe_b64decode, media_spool):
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
                report = core.backup_report(_BACKUP_NAMES, False)
                _check_copy(conn, replace(cfg, data_key=new_key), report, check_media=False)
                core.database_seal_copy(conn, report)
            core.publish_rotation(original, candidate, backup, target)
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
    files = _backup_folder, _newest_backup, shutil.disk_usage, secrets.token_hex
    return core.check_snapshot(state.CFG, path, _BACKUP_NAMES, VERIFY_RESERVE, clock.NOW, files, _check_copy)


def check_summary(out: dict, *, notified: bool) -> dict:
    """Краткий итог verify_backup для `settings`: без путей, имён и слов — флаг, число проблем, время
    проверки и время копии (None — копии нет). notified — о провале уже знают (проверка из панели);
    пропуск (`skipped`) — не провал, уведомлять не о чем."""
    return core.backup_summary(out, _BACKUP_NAMES, notified, clock.NOW())


def record_check(conn: sqlite3.Connection, out: dict, *, notified: bool = False) -> None:
    _record_result(conn, CHECK_KEY, check_summary(out, notified=notified))


def _record_result(conn: sqlite3.Connection, key: str, result: dict) -> None:
    core.snapshot_record(conn, key, result)


def last_check(conn: sqlite3.Connection) -> "dict | None":
    return core.snapshot_result(conn, CHECK_KEY)


def last_copy(conn: sqlite3.Connection) -> "dict | None":
    return core.snapshot_result(conn, COPY_KEY)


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
    print(core.json_encode(out, ensure_ascii=False, indent=1))
    if not argv and state.CFG.db_path.is_file():     # sqlite3.connect завёл бы пустую базу
        try:
            conn = db.connect(state.CFG.db_path)
            try:
                record_check(conn, out)
            finally:
                conn.close()
        except sqlite3.Error as e:
            print(f"итог проверки не записан в базу ({type(e).__name__})", file=sys.stderr)
    return core.backup_status(out)


def reconcile_media(source: Path, folder: Path, *, list_paths=False) -> dict:
    """Compare a standalone SQLite backup with regular files in the user directories."""
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        expected = core.backup_media(core.snapshot_media(conn))

    return core.backup_inventory(folder, expected, list_paths)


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
    return core.snapshot_result(conn, "restore_rehearsal")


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
            report = core.backup_report(_BACKUP_NAMES, False)
            credentials = secrets.token_hex(12), secrets.token_urlsafe(24), secrets.token_hex(16)
            with closing(db.connect(copy)) as conn:
                _check_copy(conn, cfg, report, check_media=False)
                payload = core.rehearsal_prepare(conn, meta, report, _BACKUP_NAMES, credentials,
                                                 (db.next_user_id, security.hash_password, clock.NOW, media_dir))
                if payload is None:
                    return 1
            env, args = core.rehearsal_launch(os.environ, key, copy, media_dir, origin, sys.executable,
                                              Path(__file__).parent, sock)
            meta["stage"] = "startup"
            with subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as web:
                try:
                    with httpx.Client(base_url=origin, transport=_RehearsalTransport(uds=str(sock)),
                                      timeout=5, trust_env=False) as client:
                        if not core.rehearsal_probe(web, client, meta, credentials, (origin, auth.COOKIE, payload),
                                                    (time.monotonic, time.sleep, httpx.HTTPError)):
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
        print(core.json_encode(meta))


def main(argv: list[str]) -> int:
    try:
        command, args = core.operator_command(argv, os.environ.get("STUDIO_MEDIA_DIR"), config.load, _newest_backup,
                                              lambda: read_pairs(sys.stdin.read()))
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1 if argv[0] == "rehearse-restore" and len(argv) == 3 else 2
    handlers = {"set-email": set_email, "recover-email": recover_email, "create-admin": create_admin, "backup": backup,
                "verify-backup": verify_command, "rotate-data-key": rotate_data_key}
    if command in handlers:
        return handlers[command](*args)
    if command == "migration-backup":
        try:
            return migration_backup(config.load())
        except (OSError, sqlite3.Error, RuntimeError) as exc:
            print(f"migration backup failed ({type(exc).__name__})", file=sys.stderr)
            return 1
    if command == "rehearse-restore":
        return rehearsal(*args) if args[0] is not None else 1
    if command == "record-rehearsal":
        with closing(db.connect(config.load().db_path)) as conn:
            _record_result(conn, "restore_rehearsal", {"ok": args[0], "at": clock.NOW()})
        return 0
    if command == "reconcile-media":
        try:
            report = reconcile_media(args[0], args[1], list_paths=args[2])
        except (OSError, sqlite3.Error, ValueError, TypeError):
            print("сверка медиа не выполнена: копия или хранилище недоступны либо повреждены", file=sys.stderr)
            return 1
        print(core.json_encode(report, ensure_ascii=False))
        return 0
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
