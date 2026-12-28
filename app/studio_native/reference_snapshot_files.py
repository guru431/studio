"""Публикация копий и изолированная репетиция восстановления."""
from contextlib import suppress
import os
from pathlib import Path

from .reference_maintenance import backup_selection
from .reference_stream_digests import stream_sha256


def publish_snapshot(local, target, copy, replace):
    target.parent.mkdir(mode=0o700, exist_ok=True)
    with suppress(OSError):
        target.parent.chmod(0o700)
    staged = target.with_name(f".{target.name}.part")
    try:
        copy(local, staged)
        with suppress(OSError):
            staged.chmod(0o600)
        with local.open("rb") as original, staged.open("r+b") as published:
            os.fsync(published.fileno())
            expected = stream_sha256(original, 256 << 10)
            if expected != stream_sha256(published, 256 << 10):
                raise OSError("backup differs from the verified local snapshot")
        replace(staged, target)
    finally:
        staged.unlink(missing_ok=True)


def retire_snapshots(folder, published, migration):
    daily = list(folder.iterdir())
    try:
        migration_paths = list((folder / "migrations").iterdir())
    except FileNotFoundError:  # Предмиграционных снимков может ещё не быть.
        migration_paths = []
    for stale in backup_selection(daily, migration_paths, published, migration):
        stale.unlink()


def publish_rotation(original, candidate, backup, target):
    for database in (original, candidate):
        database.chmod(0o600)
        with database.open("rb+") as stream:
            os.fsync(stream.fileno())
    os.link(original, backup)
    os.link(candidate, target)


def remove_verification(tmp):
    for extra in ("", "-journal", "-wal", "-shm"):
        Path(f"{tmp}{extra}").unlink(missing_ok=True)


def rehearsal_records(conn, uid, login, password_hash, now, file_id, file):
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created, email) VALUES (?, ?, ?, ?, ?, ?)",
                 (uid, login, "Rehearsal", password_hash, now(),
                  f"{login}@example.com"))
    payload = b"Studio rehearsal\n"
    file.write_bytes(payload)
    conn.execute("INSERT INTO media(id, user_id, rel_path, mime, size, has_thumb, download_name, created)"
                 " VALUES (?, ?, 'rehearsal.txt', 'text/plain', ?, 0, 'rehearsal.txt', ?)",
                 (file_id, uid, len(payload), now()))
    return payload


def rehearsal_launch(environment, key, copy, media_dir, origin, executable, app, sock):
    env = {name: value for name, value in environment.items() if not name.startswith("STUDIO_")}
    env.update(STUDIO_DATA_KEY=key, STUDIO_DB=str(copy), STUDIO_MEDIA_DIR=str(media_dir), STUDIO_ORIGIN=origin,
               STUDIO_REHEARSAL_CHILD="1")
    args = [executable, "-m", "uvicorn", "main:app", "--app-dir", str(app),
            "--uds", str(sock), "--no-access-log"]
    return env, args
