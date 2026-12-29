"""Проверка отдельной копии и ротация на переданном соединении SQLite."""
from pathlib import Path
import shutil
import sqlite3

from .reference_agent_json import json_decode, json_encode
from .reference_backup_checks import backup_space
from .reference_backup_report import backup_report
from .reference_backup_store import backup_prepare, backup_check_files, backup_check_fields, backup_rotate_fields
from .reference_maintenance import backup_complete
from .reference_service_records import service_init_setting, service_setting, service_put_setting
from .reference_snapshot_files import remove_verification


def verify_database(conn, cfg, out, schema, fields, crypto, media):
    fernet, invalid = crypto
    if not backup_prepare(conn, out, *schema):
        return
    key = fernet(cfg.data_key)

    def readable(blob):
        try:
            key.decrypt(blob.encode("utf-8") if isinstance(blob, str) else blob).decode("utf-8")
        except (invalid, TypeError, UnicodeError):
            return False
        return True

    backup_check_fields(conn, out, fields, readable)
    if media is not None:
        backup_check_files(conn, out, cfg.media_dir, *media)


class RotationCipher:
    def __init__(self, before, after):
        self.before, self.after = before, after

    def __call__(self, blob):
        raw = self.before.decrypt(blob.encode("ascii") if isinstance(blob, str) else blob)
        raw.decode("utf-8")
        changed = self.after.encrypt(raw)
        return changed.decode("ascii") if isinstance(blob, str) else changed


def rotate_database(conn, version, updates, sources, seed, after, cleaner):
    key, old = seed
    backup_rotate_fields(conn, version, sources.STAMP_ALIAS_PREFIX, updates, sources.cipher_stamp)
    service_init_setting(conn, key, after.encrypt(old.encode("ascii")))
    row = service_setting(conn, cleaner.SETTINGS_KEY)
    if row is not None:
        blob = row[0].encode("ascii") if isinstance(row[0], str) else row[0]
        settings = json_decode(after.decrypt(blob))
        if not isinstance(settings, dict):
            raise ValueError("invalid Cleaner settings")
        policy = cleaner._policy_value(blob, {"forced": settings.get("forced", False), "web": settings.get("web", False)})
        service_put_setting(conn, cleaner.POLICY_KEY, policy)


def check_snapshot(cfg, path, names, reserve, clock, files, check):
    folder, newest, usage, token = files
    start = clock()
    out = backup_report(names, True)
    try:
        source = Path(path) if path else newest(folder(cfg))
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
    if not backup_space(out, info.st_size, usage(cfg.tmp_dir).free, reserve):
        out["took"] = round(clock() - start, 1)
        return out
    tmp = cfg.tmp_dir / f"verify-{token(8)}.db"
    try:
        shutil.copyfile(source, tmp)
        conn = sqlite3.connect(tmp, isolation_level=None)
        try:
            check(conn, cfg, out)
        finally:
            conn.close()
    except (OSError, sqlite3.Error) as e:
        out["problems"].append(f"копию не удалось прочитать ({type(e).__name__})")
    finally:
        remove_verification(tmp)
    backup_complete(out, clock() - start)
    return out


def snapshot_record(db, key, result):
    service_put_setting(db, key, json_encode(result))


def snapshot_result(db, key):
    row = service_setting(db, key)
    return json_decode(row[0]) if row else None
