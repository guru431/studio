"""Обрыв миграции, вложенность транзакций и ошибки при самой фиксации."""
from contextlib import closing
import sqlite3

import pytest

from studio_native import core, reference


@pytest.mark.parametrize("engine", [reference, core])
def test_migration_rollback_and_retry(engine):
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        engine.migrate_database(db, 1, "CREATE TABLE data(id);", {})
        steps = {2: "INSERT INTO data VALUES(2);", 3: "INVALID;"}
        with pytest.raises(sqlite3.OperationalError):
            engine.migrate_database(db, 3, "", steps)
        assert not db.in_transaction
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        assert db.execute("SELECT * FROM data").fetchall() == []
        steps[3] = "INSERT INTO data VALUES(3);"
        engine.migrate_database(db, 3, "", steps)
        engine.migrate_database(db, 3, "", {})
        engine.migrate_database(db, 2, "", {})
        assert db.execute("SELECT * FROM data").fetchall() == [(2,), (3,)]
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3


@pytest.mark.parametrize("engine", [reference, core])
def test_transaction_owner_deferred_constraints_and_cancellation(engine):
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.executescript("PRAGMA foreign_keys=ON; CREATE TABLE parent(id INTEGER PRIMARY KEY);"
                         "CREATE TABLE child(id REFERENCES parent DEFERRABLE INITIALLY DEFERRED);")
        with pytest.raises(sqlite3.IntegrityError):
            with engine.WriteTransaction(db, True):
                with engine.WriteTransaction(db, False):
                    db.execute("INSERT INTO child VALUES(1)")
                assert db.in_transaction
        assert not db.in_transaction
        with pytest.raises(KeyboardInterrupt):
            with engine.WriteTransaction(db, False):
                db.execute("INSERT INTO parent VALUES(1)")
                raise KeyboardInterrupt
        assert not db.in_transaction
        with engine.WriteTransaction(db, False):
            with pytest.raises(ValueError):
                with engine.WriteTransaction(db, True):
                    db.execute("INSERT INTO parent VALUES(1)")
                    raise ValueError
            db.execute("INSERT INTO child VALUES(1)")
        assert db.execute("SELECT * FROM child").fetchall() == [(1,)]
        assert not db.in_transaction
