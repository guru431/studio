"""Контракты записи дерева проекта, приём файла и повторный допуск ссылок."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace
import unicodedata
from urllib.parse import unquote

from fastapi import HTTPException
import pytest

from studio_native import core


@pytest.fixture
def tree():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE chat_project_files(
                id PRIMARY KEY, project_id, user_id, parent_id, name, name_key, created, media_id, source_section,
                mtime, expires_at, UNIQUE(project_id, parent_id, name_key)
            );
            CREATE TABLE media(id, user_id, size, mime, rel_path);
            INSERT INTO chat_project_files(id, project_id, user_id, name, name_key, mtime)
            VALUES ('folder', 'p', 7, 'Docs', 'docs', 10);
        """)
        yield db


def reason(status, code, message):
    return HTTPException(status, {"code": code, "message": message})


def test_insert_rolls_back_parent_time_and_maps_only_duplicate_names(tree):
    def fail(pid):
        assert pid == "p" and tree.in_transaction
        raise RuntimeError("index")

    def save(ident, name, launch):
        handlers = lambda: SimpleNamespace(hex=ident), lambda: 15, launch
        return core.project_insert_entry(tree, (7, "p", "folder"), name, ("mid", "chat", 5), handlers, sqlite3, reason)

    with pytest.raises(RuntimeError, match="index"):
        save("a", "sample.txt", fail)
    assert not tree.in_transaction
    assert [tuple(row) for row in tree.execute("SELECT id, mtime FROM chat_project_files")] == [("folder", 10)]
    assert save("a", "sample.txt", lambda pid: None) == {"id": "a"}
    with pytest.raises(HTTPException) as error:
        save("b", "SAMPLE.TXT", fail)
    assert error.value.status_code == 409 and error.value.detail["code"] == "exists"
    with pytest.raises(sqlite3.IntegrityError):
        save("a", "other.txt", fail)
    assert [tuple(row) for row in tree.execute("SELECT id, mtime FROM chat_project_files ORDER BY id")] == [
        ("a", 5), ("folder", 15)]


def test_preview_preserves_order_and_checks_each_parent_once(tree):
    calls = []
    pairs = [("Docs/a.txt", 1), ("docs/Ай", 1), ("Docs/Ай", 1), ("file.", 1), ("Docs/b", 1 << 80)]
    body = SimpleNamespace(parent=None, files=[SimpleNamespace(path=path, size=size) for path, size in pairs])
    handlers = (lambda uid, pid, *, write: calls.append((uid, pid, write)), lambda *_: 0,
                unicodedata.normalize, lambda: 15)
    sql = []
    tree.set_trace_callback(sql.append)
    result = core.project_import_preview(tree, 7, "p", body, (20, 180, 100), handlers)
    assert calls == [(7, "p", True)] and len(sql) == 2
    assert result["issues"] == [None, None, "exists", "invalid", "too_large"]


def test_folder_depth_and_selection_resolve_only_current_rows_of_the_same_project(tree):
    a, b = "a" * 32, "b" * 32
    tree.executemany("INSERT INTO chat_project_files(id, project_id, user_id, parent_id, name, name_key, expires_at) "
                     "VALUES (?, 'p', 7, ?, ?, ?, ?)",
                     [(a, "folder", "Child", "child", 20), (b, None, "Second", "second", None)])
    now = lambda: 10
    assert core.project_require_folder(tree, "p", a, now, False, 2, reason) == 2
    with pytest.raises(HTTPException) as rejection:
        core.project_require_folder(tree, "p", a, now, True, 2, reason)
    assert rejection.value.status_code == 422
    assert [r["id"] for r in core.project_selection_items(tree, "p", [a, a], 2, now, reason)] == [a]
    for pid, ids, stamp, status in (("p", [a, b], 10, 422), ("other", [a], 10, 404), ("p", [a], 20, 404)):
        with pytest.raises(HTTPException) as rejection:
            core.project_selection_items(tree, pid, ids, 2, lambda: stamp, reason)
        assert rejection.value.status_code == status


def test_upload_plan_and_commit_recheck_before_insert():
    calls = []
    check = lambda uid: calls.append(uid)
    access = lambda uid, pid, *, write: calls.append((uid, pid, write))
    folder = lambda pid, parent: calls.append((pid, parent))
    settings = check, access, folder, str.strip, unquote, reason
    checksum = "a" * 64
    headers = {"content-range": "bytes 4-5/6", "x-studio-name": "a.txt", "x-studio-upload-checksum": checksum}
    plan = core.project_upload_start(7, "p", headers, (100, 4), ({}, set()), settings)
    assert plan[-1] == (("p", None, "a.txt", 6, checksum), (4, 5, 100, 4), (5, 6, checksum))
    assert calls == [7, (7, "p", True), ("p", None)]
    calls.clear()

    def denied(uid, pid, *, write):
        raise PermissionError()

    with pytest.raises(PermissionError):
        core.project_upload_commit(7, "p", "session", (None, "a.txt", "mid", None), None,
                                   (calls.append, check, denied, folder, None))
    assert calls == ["session", 7]
    with pytest.raises(HTTPException) as error:
        core.project_upload_start(7, "p", headers | {"content-range": "bytes 1-2/6"}, (100, 4), ({}, set()), settings)
    assert error.value.status_code == 422


def test_revoked_session_stops_publication_before_issuing_either_token():
    def reject(request):
        raise PermissionError(request)

    with pytest.raises(PermissionError, match="project"):
        core.project_link_issued(None, "project", None, (1, [], None), (None, None, 100, None),
                                 (None,) * 4, (None, None, None, None, None, reject))
    with pytest.raises(PermissionError, match="personal"):
        core.personal_link_issue(None, "personal", (1, 2, "stamp"), ("file", {}, "hash", 20), (100, 600),
                                 (None,) * 4, (None, None, None, reject))


def test_preview_is_cached_by_owner_and_expires_before_the_next_conversion():
    key = 7, "file"
    cache = {key: (20, b"saved")}

    def plan(uid, now):
        return core.personal_preview_plan((uid, "file"), "Book.ODT", ("office", None),
                                          (100, 200, 300), cache, (None, None, lambda: now))

    assert plan(7, 19) == ("office", False, 1, 300, b"saved", None)
    assert plan(8, 19) == ("office", False, 1, 300, None, ".odt")
    assert plan(7, 20) == plan(8, 19) and not cache


def test_protected_web_preview_requires_source_mode():
    def asset(uid, pid, item):
        assert (uid, pid, item) == (7, "p", "id")
        return 7, "m", "note.svg", "image/svg+xml"

    checks = asset, lambda *_: "svg", lambda *_: True
    with pytest.raises(HTTPException) as rejection:
        core.project_preview_access(7, "p", "id", False, checks, reason, "denied")
    assert rejection.value.status_code == 409 and rejection.value.detail["code"] == "protected"
    assert core.project_preview_access(7, "p", "id", True, checks, reason, "denied") == (7, "m", "note.svg", None)


def test_link_attempt_reserves_its_slot_after_origin_check_before_token_lookup():
    events = []

    def throttle(*args):
        events.append(args)
        raise HTTPException(429)

    controls = events.append, throttle, lambda request: "digest"
    headers = {"Cache-Control": "no-store"}
    with pytest.raises(HTTPException) as rejection:
        core.personal_link_attempt(None, "request", "invalid", (30, 900), controls, (None,) * 4, (HTTPException, headers))
    assert events == ["request", ("file_link", "digest", 30, 900)]
    assert rejection.value.status_code == 429 and rejection.value.headers == headers


def test_index_schedule_signals_an_active_pass_and_launches_only_enabled_projects(tree):
    tree.executescript("CREATE TABLE chat_projects(id, file_search); INSERT INTO chat_projects VALUES ('p', 1);")
    running = SimpleNamespace(done=lambda: False)
    idle = SimpleNamespace(done=lambda: True)
    assert core.project_schedule_index(None, "p", running, False, None, None) == (running, True)
    assert core.project_schedule_index(tree, "disabled", idle, False, None, None) == (idle, False)
    assert core.project_schedule_index(tree, "p", idle, False, str.upper, lambda: "task") == ("TASK", False)


def test_archive_rechecks_each_author_and_refuses_a_protected_source(tree, tmp_path):
    tree.executescript("""
        INSERT INTO media VALUES ('a', 7, 1, 'text/plain', 'a-data'), ('b', 8, 1, 'text/plain', 'b-data');
        INSERT INTO chat_project_files(id, project_id, user_id, parent_id, name, name_key, media_id, created)
        VALUES ('first', 'p', 7, 'folder', 'a', 'a', 'a', 1), ('second', 'p', 8, 'folder', 'b', 'b', 'b', 2);
    """)
    checked = []
    require = lambda owner, mid: checked.append((owner, mid))
    handlers = lambda: 10, require, lambda uid, owner, mid: uid == owner, tmp_path, lambda *_: False, reason
    roots = core.project_tree_read(tree, "p", None, 10, True)
    assets = {}
    entries = core.project_zip_rows(tree, 7, "p", assets, roots, True, handlers)
    assert checked == [(7, "a"), (8, "b")] and assets == {tmp_path / "a-data": (7, "a")}
    assert entries == [("Docs/", None, 10), ("Docs/a", tmp_path / "a-data", 1)]
    children = core.project_tree_read(tree, "p", "folder", 10, True)
    with pytest.raises(HTTPException) as rejection:
        core.project_zip_rows(tree, 7, "p", {}, children[1:], True, handlers)
    assert rejection.value.status_code == 404
    with pytest.raises(HTTPException) as rejection:
        core.project_zip_rows(tree, 7, "p", {}, roots, False, (*handlers[:4], lambda *_: True, reason))
    assert rejection.value.detail["code"] == "protected"
