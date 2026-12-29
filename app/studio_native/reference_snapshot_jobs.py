"""Резервная копия на диск хранилища под внешней блокировкой."""
from contextlib import closing
import sqlite3

from .reference_database_handles import database_snapshot
from .reference_snapshot_index import snapshot_parts
from .reference_snapshot_verification import snapshot_record


def snapshot_folder(cfg, mount, run):
    folder = cfg.media_dir / "backup"
    if mount:
        fs = run(["findmnt", "-n", "-o", "FSTYPE", "--mountpoint", str(folder)], capture_output=True, text=True)
        if fs.returncode or fs.stdout.strip() != "cifs":
            raise OSError("backup CIFS mount unavailable")
    return folder


def snapshot_daily(cfg, name, operations, out, err):
    get_folder, publish, rotate = operations
    local = cfg.db_path.with_name(f".{name}.part")
    try:
        folder = get_folder(cfg)
        # и снимки убитых запусков прежних суток: запуски сериализованы блокировкой, чужого живого снимка нет
        snapshot_parts(cfg.db_path.parent, True, None)
        with closing(sqlite3.connect(cfg.db_path)) as src, closing(sqlite3.connect(local)) as dst:
            database_snapshot(src, dst, None)
        publish(local, folder / name)
    except (OSError, sqlite3.Error) as e:
        print(f"копия базы не сделана ({type(e).__name__})", file=err)
        return 1
    finally:
        try:
            local.unlink(missing_ok=True)
        except OSError as e:
            print(f"локальный снимок не убран ({type(e).__name__})", file=err)
    print(f"копия базы: {name}", file=out)
    try:
        rotate(folder, folder / name)
        snapshot_parts(folder, False, None)
    except OSError as e:
        print(f"старые копии не убраны ({type(e).__name__})", file=err)
        return 1
    return 0


def snapshot_record_copy(cfg, key, ok, now, err):
    try:
        with closing(sqlite3.connect(cfg.db_path, isolation_level=None)) as conn:
            snapshot_record(conn, key, {"ok": ok, "at": now(), "notified": ok})
    except sqlite3.Error as exc:
        print(f"итог копирования не записан в базу ({type(exc).__name__})", file=err)
