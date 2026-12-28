"""Настройка соединений, чтение истории и проверка снимков."""
from contextlib import closing, nullcontext
from pathlib import Path
import sqlite3

from .reference_history_queries import history_cursor
from .reference_operator_store import operator_promote


def _configure(conn, writer):
    try:
        conn.row_factory = sqlite3.Row
        conn.create_function("casefold", 1, str.casefold, deterministic=True)
        if writer:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
        return conn
    except BaseException:
        conn.close()
        raise


def database_connect(path, cached):
    return _configure(sqlite3.connect(path, check_same_thread=False, isolation_level=None, cached_statements=cached), True)


class DatabaseReader:
    def __init__(self, conn):
        location = conn.execute("PRAGMA database_list").fetchone()[2]
        self.uri = Path(location).as_uri() + "?mode=ro" if location else None
        self.memory = None if location else conn

    def __call__(self):
        if self.uri is None:
            return nullcontext(self.memory)
        return closing(_configure(sqlite3.connect(self.uri, uri=True), False))


def database_history(db, projection, uid, extra, cursor, limit):
    return db.execute(*history_cursor(projection, uid, extra, *cursor, limit))


def database_integrity(db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise sqlite3.DatabaseError("backup integrity check failed")


def database_snapshot(source, destination, schema):
    source.backup(destination)
    destination.execute("PRAGMA journal_mode=DELETE")
    if schema is not None and destination.execute("PRAGMA user_version").fetchone()[0] != schema:
        raise sqlite3.DatabaseError("schema changed during backup")


def database_seal_copy(db, report):
    if report["problems"]:
        raise ValueError("verification failed")
    db.execute("PRAGMA journal_mode=DELETE")


def operator_update_admin(db, uid, reset):
    db.execute("BEGIN")
    try:
        if not operator_promote(db, uid, reset):
            return False
        db.execute("COMMIT")
        return True
    finally:
        if db.in_transaction:
            db.execute("ROLLBACK")
