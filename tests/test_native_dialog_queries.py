"""Контракты выдачи данных диалога и копирования при ветвлении."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    actual = getattr(core, name)(*args)
    assert actual == expected, name
    return actual


def test_dialog_cursors_and_scoped_attachments():
    import chat_projects
    same("dialog_list_query", chat_projects, 1, 50.5, 10)
    key = "x' ;--"
    for before, since in (("x", None), (None, "x"), (None, None)):
        for point in (None, (123.5, 9)):
            same("dialog_page_query", key, before, since, point)
    first, last = {"created": 1.5, "rowid": 2}, {"created": 1.5, "rowid": 5}
    for page in (None, [], [first], [first, last]):
        data = same("dialog_attachments_query", key, page)
        if data:
            assert key not in data[0] and data[1][0] == key
            assert ("CASE WHEN a.text IS NOT NULL" in data[0]) == bool(page)
    for target in (first, None):
        same("dialog_scans_query", key, target)
    for scans in (True, False):
        same("dialog_dependencies_query", 7, [key, "b"], scans)


def test_project_member_visibility_order_and_pagination():
    import chat_projects
    import my_files
    key = "x' ;--"
    same("project_member_queries", key, 2, SimpleNamespace(role="viewer", offset=15), 100, chat_projects.DIALOG_WRITABLE)
    same("project_member_files_query", key, 40., "SELECT user_id, media_id FROM protected_files")
    same("project_trash_queries", key, [dict(id="1"), dict(id=key)])
    for sort in my_files.MEDIA_SORT_COLUMNS:
        for direction in ("asc", "desc"):
            order = same("media_ordering", my_files.MEDIA_SORT_COLUMNS, sort, direction)
            for mid, after in (("", ""), ("", key), ("1", key)):
                sql, args = same("studio_files_query", my_files.STUDIO_FILES, order, 1, 100,
                                 (mid, after, "chat", key), ("z",))
                assert key not in sql and args["project"] == key
                assert ("after" in args) == (bool(after) and not mid)
                same("project_dialog_files_query", ("A", "B"), order, 5, key, (after, mid), 10, True)


def test_fork_fields_origin_and_draft_attachments():
    row = dict(title="чат", connection_id=2, model="m", mcp_model_sid=None, role_id=None, thinking=1,
               effort=None, mcp_ids="[]", mcp_off="[]", mcp_tools_off="{}", protected_used=1, web=1,
               project_id="p", sampling=None)
    assert same("fork_dialog_values", 9, "c", row, None, 2.5)[13] == 0
    assert same("fork_dialog_values", 9, "c", row | {"protected_used": 0}, "", 3.5)[13] == 1
    rows = [dict(id="a", name="А", generation_origin="parent"), dict(id="b", name="Б", generation_origin=None)]
    ids = {"a": "x", "b": "y"}
    assert same("fork_bindings", rows, ids, "new", None, ("name",)) == [("x", "new", "parent", "А"), ("y", "new", "b", "Б")]
    files = [dict(id="f", message_id="b", name="С", created=0)]
    same("fork_bindings", files, {"f": "ff"}, 9, ids, ("name",))
    _, values = same("fork_drafts", files, ["ff"], 9, 3.5, ("name", "created"))
    assert values == [("ff", 9, "С", 3.5)] and files[0]["created"] == 0
