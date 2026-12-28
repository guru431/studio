"""Проверка операций с файлами личного проекта в одной транзакции SQLite."""
from contextlib import closing
import sqlite3

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_tree_and_index_queries():
    for indexed in (True, False):
        assert core.project_tree_query("p", None, 4, indexed) == reference.project_tree_query("p", None, 4, indexed)
        for match in (None, "слово"):
            args = "p", "слово", match, 7, indexed
            assert core.project_search_queries(*args) == reference.project_search_queries(*args)
    for row in (None, dict(id="f", seq=1, media_id="m", user_id=2)):
        for text in (None, "", "вложение"):
            args = row, text, lambda uid, mid: uid == 2, lambda: 10
            assert core.project_index_write(*args) == reference.project_index_write(*args)


def _tree(api):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE chat_projects(id, user_id, inbox);
            CREATE TABLE chat_project_files(id PRIMARY KEY, project_id, user_id, parent_id, name, name_key, created,
                                             media_id, source_section, mtime, ttl_days, expires_at);
            CREATE TABLE chat_project_mcp_sources(file_id,server_id, UNIQUE(file_id,server_id));
            CREATE TABLE project_file_trash(project_id,root_id);
            CREATE TABLE media(id,user_id);
            INSERT INTO chat_projects VALUES ('p',7,0), ('q',9,0), ('inbox',9,1);
            INSERT INTO media VALUES ('img',9);
            INSERT INTO project_file_trash VALUES ('q','deleted');
        """)
        generated = iter("abcd")

        def available(pid, parent, name):
            return name

        def add(*params):
            db.execute(*api.project_file_write(*params[:6], tuple(params[6:]) or (None, None, None)))

        handlers = available, generated.__next__, add
        files = [("Книга", "img"), ("Ещё", "img")]
        names = api.project_results(db, 9, ("p", "root", "Файлы"), files, 3, 10, handlers)
        assert names == ["Книга", "Книга"]
        for uid, path, expected in ((7, "Файлы/Книга", None), (9, "Файлы", None), (9, r"Файлы\Книга", "a"),
                                    (9, "Файлы/Книга/файл", None)):
            assert api.project_path_id(db, uid, "p", path, 2, str) == expected
        item = dict(id="deleted", user_id=7, name="Каталог", parent_id="lost", created=2, mtime=1,
                    source_section=None, media_id=None, ttl_days=None, sources="[]")
        group = [item, dict(item, id="entry", name="Файл", user_id=9, media_id="new",
                            parent_id="deleted", ttl_days=2, sources="[42]")]
        restored = api.project_restore_tree(db, "q", group, "deleted", handlers, lambda: 11)
        assert restored == {"id": "b", "name": "Каталог", "parent": None}
        assert db.execute("SELECT expires_at FROM chat_project_files WHERE id='c'").fetchone()[0] == 11 + 2 * 86400
        assert db.execute("SELECT * FROM project_file_trash").fetchone() is None
        api.project_preserve_members(db, 7, lambda uid: "inbox", available, lambda: 7)
        assert db.execute("SELECT project_id FROM chat_project_files WHERE id='a'").fetchone()[0] == "inbox"
        assert db.execute("SELECT parent_id FROM chat_project_files WHERE id='c'").fetchone()[0] is None
        return ([tuple(r) for r in db.execute("SELECT * FROM chat_project_files ORDER BY id")],
                [tuple(r) for r in db.execute("SELECT * FROM chat_project_mcp_sources ORDER BY file_id")])


def test_restored_paths_file_origin_and_reparent():
    saved = _tree(core)
    assert saved == _tree(reference)
    assert saved[1] == [("a", 3), ("c", 42)]
