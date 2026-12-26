"""Соединение SQLite и схема базы (версия — VERSION).

Новая база получает SCHEMA сразу последней версии; прежняя — шаги STEPS от своей версии.
Шаг только добавляет: код предыдущей выкладки (откат install.sh) с новой базой работает."""
import sqlite3
from contextlib import closing, nullcontext
from pathlib import Path

import db_migrations
from db_migrations import DEFAULT_THEME, SCHEMA, STEPS, STUDIO_CLI_GROUP_KEY, YANDEX_DISK_GROUP

VERSION = 119


def __getattr__(name):
    # Прежние потребители исторических SQL-констант продолжают обращаться к db.CODE_23 и аналогам.
    if name.isupper():
        return getattr(db_migrations, name)
    raise AttributeError(name)


def reader(conn):
    """Фабрика отдельного соединения чтения; временная база в памяти имеет одно соединение."""
    location = conn.execute("PRAGMA database_list").fetchone()[2]
    if not location:
        return lambda: nullcontext(conn)
    uri = Path(location).as_uri() + "?mode=ro"
    def open_reader():
        db = sqlite3.connect(uri, uri=True)
        db.row_factory = sqlite3.Row
        db.create_function("casefold", 1, str.casefold, deterministic=True)
        return closing(db)
    return open_reader


def connect(path: Path | str, *, cached_statements: int = 128) -> sqlite3.Connection:
    """Автокоммит (isolation_level=None): транзакции — явным BEGIN."""
    conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, cached_statements=cached_statements)
    conn.row_factory = sqlite3.Row
    conn.create_function("casefold", 1, str.casefold, deterministic=True)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def page(conn: sqlite3.Connection, table: str, user_id: int, before: "float | None", before_id: "str | None",
         limit: int, columns: str = "*", extra: str = "", extra_args: tuple = (), *,
         after: "tuple[float, str] | None" = None) -> sqlite3.Cursor:
    """Страница ленты истории (images, videos, transcripts, speeches): новые сверху — created, затем id по
    убыванию. Курсор — created и id последней записи прежней страницы: у записей бывает одно время.
    Без before_id (вкладка до выкладки составного курсора) — только created, записи того же времени
    пропадают. after — (created, id) записи: limit ближайших более новых, в том же порядке ленты
    (просмотр листает от записи вне загруженной ленты). table, columns и extra (« AND …» с extra_args) —
    из кода, не из запроса."""
    if after is not None:
        return conn.execute(f"SELECT * FROM (SELECT {columns} FROM {table} WHERE user_id = ?{extra}"
                            " AND (created > ? OR (created = ? AND id > ?)) ORDER BY created, id LIMIT ?)"
                            " ORDER BY created DESC, id DESC",
                            (user_id, *extra_args, after[0], after[0], after[1], limit))
    if before is None:
        where, args = "", ()
    elif before_id is None:
        where, args = " AND created < ?", (before,)
    else:
        where, args = " AND (created < ? OR (created = ? AND id < ?))", (before, before, before_id)
    return conn.execute(f"SELECT {columns} FROM {table} WHERE user_id = ?{extra}{where}"
                        " ORDER BY created DESC, id DESC LIMIT ?", (user_id, *extra_args, *args, limit))


#: наибольший id удалённой учётки (settings): `users.id` без AUTOINCREMENT, а SQLite выдал бы max(id) + 1 — и новой
#: учётке достались бы хвосты прежней (очереди удаления `purge`, `cleaner_deletions`, паузы почты, каталог `u<id>/`)
USER_SEQ = "user_seq"


def next_user_id(conn: sqlite3.Connection) -> int:
    """id новой учётки — после всех бывших: живых, удалённых (`USER_SEQ`) и тех, чьи хвосты остались в очередях
    удаления с прежних удалений до учёта. Без шага схемы: прежний код настройку не читает и хуже не делает."""
    return conn.execute(
        "SELECT max(coalesce((SELECT max(id) FROM users), 0),"
        " coalesce((SELECT CAST(value AS INTEGER) FROM settings WHERE key = ?), 0),"
        " coalesce((SELECT max(user_id) FROM purge), 0),"
        " coalesce((SELECT max(user_id) FROM cleaner_deletions), 0)) + 1", (USER_SEQ,)).fetchone()[0]


def retire_user_id(conn: sqlite3.Connection, uid: int) -> None:
    """Перед удалением учётки: её id больше не выдаётся (`next_user_id`)."""
    conn.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key)"
                 " DO UPDATE SET value = max(CAST(value AS INTEGER), CAST(excluded.value AS INTEGER))",
                 (USER_SEQ, str(uid)))


def migrate(conn: sqlite3.Connection) -> None:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    if current >= VERSION:
        return
    body = SCHEMA if current == 0 else "\n".join(STEPS[v] for v in range(current + 1, VERSION + 1))
    # одной транзакцией: обрыв посреди не оставит полсхемы со старой user_version
    try:
        conn.executescript(f"BEGIN;\n{body}\nPRAGMA user_version = {VERSION};\nCOMMIT;")
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
