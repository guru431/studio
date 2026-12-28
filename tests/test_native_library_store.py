"""Сверка посева умолчаний, ограничений библиотек и ручной перестановки."""
from contextlib import closing
from itertools import count
import sqlite3

import pytest

import code_actions
import roles
import skills
from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _libraries(api):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE settings(key PRIMARY KEY, value);
            CREATE TABLE users(id, roles_seeded, skills_seeded, code_quick_actions);
            INSERT INTO users VALUES (1,NULL,NULL,NULL);
            CREATE TABLE role_defaults(id INTEGER PRIMARY KEY,lang,name,text,position,builtin,created,updated);
            CREATE TABLE chat_roles(id PRIMARY KEY,user_id,name,text,position,origin,created,updated);
            CREATE TABLE skill_defaults(id INTEGER PRIMARY KEY,lang,name,description,text,scope,quick,parts,position,builtin);
            CREATE TABLE skills(id PRIMARY KEY,user_id,origin,name,description,text,scope,quick,parts,position,updated);
        """)
        sequence = count(1)

        def new_id():
            return str(next(sequence))

        def now():
            return 7

        assert api.library_seed_roles(db, roles.SEEDED, roles.BUILTIN, now) > 0
        assert api.library_seed_roles(db, roles.SEEDED, roles.BUILTIN, now) is None
        assert api.library_install_roles(db, 1, "ru", False, 2, new_id, now) == 2
        assert api.library_install_roles(db, 1, "ru", False, 3, new_id, now) is None
        assert api.library_install_roles(db, 1, "ru", True, 3, new_id, now) == 1
        assert api.library_insert_role(db, 1, None, ("new", "text"), 3, new_id, now) is None
        assert api.library_insert_role(db, 1, None, ("new", "text"), 4, new_id, now) == "4"

        catalog = skills.LANGS, skills.BUILTIN, skills.Builtin
        args = db, skills.SEEDED, catalog, skills._BUTTON_BATCHES, skills.MAX_SKILLS, new_id, now
        assert api.library_seed_skills(*args) == sum(map(len, skills.BUILTIN.values()))
        assert api.library_seed_skills(*args) is None
        legacy = code_actions.for_account, code_actions.DEFAULTS, skills._BUTTON_BATCHES
        assert api.library_install_skills(db, 1, "en", False, legacy, 2, (new_id, now)) == (2, 0)
        assert api.library_install_skills(db, 1, "en", False, legacy, 3, (new_id, now)) is None
        assert api.library_install_skills(db, 1, "en", True, legacy, 3, (new_id, now)) == (1, None)
        assert not api.library_apply_order(db, 1, ["6", "5", "6"])
        assert api.library_apply_order(db, 1, ["7", "6", "5"])
        for table in ("users", "chat_roles", "skills"):
            yield [tuple(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY id")]


def test_roles_and_skills_seed_once_allow_refill_and_respect_limits():
    assert list(_libraries(core)) == list(_libraries(reference))
