"""Совместимость отбора файлов проекта с эталоном."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_public_preview_hidden_assets_and_private_pages():
    rows = [dict(id="folder", media_id=None, parent_id=None, name="folder"),
            dict(id="file", media_id="a", user_id=1, parent_id="folder", name="name"),
            dict(id="hidden", media_id="b", user_id=2, parent_id=None, name="hidden")]
    files = [dict(id="c", user_id=1, download_name="chat"), dict(id="d", user_id=2, download_name="secret")]
    def hidden(assets):
        return {key for key in assets if key[0] == 2}
    assert [r["path"] for r in same("project_member_preview", rows, files, hidden, str)] == [
        "folder/", "folder/name", "chat"]
    same("project_folder_query", "p", None, rows, lambda: 10)
    same("project_folder_query", "p", "folder", rows[1:], None)
    same("project_folder_hidden", 1, "p", rows, hidden, "SELECT 1")
    same("project_visible_files", rows, 1, lambda uid, u, mid: uid == u)
    assert not same("project_trash_visible", 1, rows, lambda uid, u, mid: uid == u)
    for page in (None, 1, 2):
        same("project_chat_rows", files, lambda uid, mid: uid == 2, page)


def test_combined_search_and_index_eligibility():
    rows = [{"id": i, "media_id": i, "user_id": 1, "excerpt": f"text{i}"} for i in range(1, 8)]
    matches = same("project_text_matches", rows, lambda uid, mid: mid > 1, lambda uid, mid: mid > 3, 5)
    assert list(matches) == [2, 3]
    items = same("project_file_matches", "p", 1, matches, rows, lambda pid, row: {"id": row["id"]},
                 lambda uid, u, mid: uid == u, 3)
    assert [r["id"] for r in items] == [2, 3, 1, 4]
    for pid, row in ((None, None), ("p", None), (None, rows[1])):
        same("project_pending_query", 10, pid, 2, row)
    for flag in (False, True):
        same("project_index_writes", "p", flag)
        same("chat_project_query", 2, None, 123, " FROM p", "1", flag)
        same("chat_project_pin", "p", 1, flag)
    same("chat_project_revoke", 1)


def test_trash_restores_parent_sources_and_lifetime():
    same("project_deleted_query", "p", 2, 2, 123, None)
    same("project_deleted_query", "p", 2, 3, 123, "i")
    for days in (0, 3, None):
        same("project_ttl_query", "i", days, 123.)
    for api in (reference, core):
        restored = {}
        root = {"id": 1, "parent_id": None, "sources": "[]"}
        child = {"id": 2, "parent_id": 1, "sources": "[8, 11]"}
        assert api.project_restore_entry(root, 1, 7, restored, 10) == (7, [])
        assert api.project_restore_entry(child, 1, 7, restored, 11) == (10, [(11, 8), (11, 11)])
        assert restored == {1: 10, 2: 11}
