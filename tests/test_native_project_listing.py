"""Проверка отбора файлов проекта."""

from studio_native import core


def test_public_preview_hidden_assets_and_private_pages(golden):
    rows = [dict(id="folder", media_id=None, parent_id=None, name="folder"),
            dict(id="file", media_id="a", user_id=1, parent_id="folder", name="name"),
            dict(id="hidden", media_id="b", user_id=2, parent_id=None, name="hidden")]
    files = [dict(id="c", user_id=1, download_name="chat"), dict(id="d", user_id=2, download_name="secret")]
    def hidden(assets):
        return {key for key in assets if key[0] == 2}
    assert [r["path"] for r in golden(core.project_member_preview, rows, files, hidden, str)] == [
        "folder/", "folder/name", "chat"]
    golden(core.project_folder_query, "p", None, rows, lambda: 10)
    assert core.project_folder_query("p", "folder", rows[1:], None) == ([], None)
    golden(core.project_folder_hidden, 1, "p", rows, hidden, "SELECT 1")
    golden(core.project_visible_files, rows, 1, lambda uid, u, mid: uid == u)
    assert not golden(core.project_trash_visible, 1, rows, lambda uid, u, mid: uid == u)
    for page in (None, 1, 2):
        golden(core.project_chat_rows, files, lambda uid, mid: uid == 2, page)


def test_combined_search_and_index_eligibility(golden):
    rows = [{"id": i, "media_id": i, "user_id": 1, "excerpt": f"text{i}"} for i in range(1, 8)]
    matches = golden(core.project_text_matches, rows, lambda uid, mid: mid > 1, lambda uid, mid: mid > 3, 5)
    assert list(matches) == [2, 3]
    items = core.project_file_matches("p", 1, matches, rows, lambda pid, row: {"id": row["id"]},
                 lambda uid, u, mid: uid == u, 3)
    assert items == [{'id': 2, 'text': 'text2'}, {'id': 3, 'text': 'text3'}, {'id': 1}, {'id': 4}]
    assert [r["id"] for r in items] == [2, 3, 1, 4]
    for pid, row in ((None, None), ("p", None), (None, rows[1])):
        golden(core.project_pending_query, 10, pid, 2, row)
    for flag in (False, True):
        golden(core.project_index_writes, "p", flag)
        golden(core.chat_project_query, 2, None, 123, " FROM p", "1", flag)
        golden(core.chat_project_pin, "p", 1, flag)
    golden(core.chat_project_revoke, 1)


def test_trash_restores_parent_sources_and_lifetime(golden):
    golden(core.project_deleted_query, "p", 2, 2, 123, None)
    golden(core.project_deleted_query, "p", 2, 3, 123, "i")
    for days in (0, 3, None):
        golden(core.project_ttl_query, "i", days, 123.)
    restored = {}
    root = {"id": 1, "parent_id": None, "sources": "[]"}
    child = {"id": 2, "parent_id": 1, "sources": "[8, 11]"}
    assert core.project_restore_entry(root, 1, 7, restored, 10) == (7, [])
    assert core.project_restore_entry(child, 1, 7, restored, 11) == (10, [(11, 8), (11, 11)])
    assert restored == {1: 10, 2: 11}
