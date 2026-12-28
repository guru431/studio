"""Схема, идентификаторы учёток и транзакции на переданном соединении SQLite."""


class WriteTransaction:
    def __init__(self, db, immediate, *, nested=True):
        self.nested = nested
        self.db = db
        self.immediate = immediate
        self.owner = None

    def __enter__(self):
        if self.owner is not None:
            raise RuntimeError("active transaction context")
        if not self.nested or not self.db.in_transaction:
            self.db.execute("BEGIN IMMEDIATE" if self.immediate else "BEGIN")
            self.owner = True
        else:
            self.owner = False

    def __exit__(self, exc, value, tb):
        owner, self.owner = self.owner, None
        if not owner:
            return
        if exc is not None:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
        else:
            try:
                self.db.execute("COMMIT")
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise


def migrate_database(db, version, schema, steps):
    current = db.execute("PRAGMA user_version").fetchone()[0]
    if current >= version:
        return
    body = schema if not current else "\n".join(steps[i] for i in range(current + 1, version + 1))
    try:
        db.executescript(f"BEGIN;\n{body}\nPRAGMA user_version = {version};\nCOMMIT;")
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise


def next_account_id(db, sequence):
    return db.execute(
        "SELECT max(coalesce((SELECT max(id) FROM users), 0),"
        " coalesce((SELECT CAST(value AS INTEGER) FROM settings WHERE key = ?), 0),"
        " coalesce((SELECT max(user_id) FROM purge), 0),"
        " coalesce((SELECT max(user_id) FROM cleaner_deletions), 0)) + 1", (sequence,)).fetchone()[0]


def retire_account_id(db, sequence, uid):
    db.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key)"
               " DO UPDATE SET value = max(CAST(value AS INTEGER), CAST(excluded.value AS INTEGER))",
               (sequence, str(uid)))
