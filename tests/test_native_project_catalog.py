"""Сверка загрузок, поиска, корзины и состава ZIP в проектах чата."""
from copy import deepcopy

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    original = deepcopy(args)
    expected = getattr(reference, name)(*original)
    actual = getattr(core, name)(*args)
    assert actual == expected
    assert args == original
    return actual


def test_project_upload_range_and_file_headers():
    for checksum in ("a" * 64, "A" * 64, "a" * 63):
        for header in ("bytes 0-3/7", "bytes 4-6/7", "bytes 4-7/7", "bytes 3-6/7", "bytes 4-7/9",
                       "bytes 00-03/04", "bytes 0-3/7\n", "bytes 0-0/0", "bytes 0-4/5"):
            same("project_block", header, checksum, 8, 4)
    for length in ("", "5", "10", "11", "000000000001", "-1", "1.5"):
        for raw in ("", "-1", "0020", "0", "8640000000000001", "+50", "٣"):
            same("project_upload_headers", "Image.JpG", length, raw, 10, {".jpg": "image/jpeg"}, {".md"})


def test_archive_names_and_selection_keep_order_and_limits():
    entries = [("фАЙЛЫ дИалогов/x.txt", None, 1), ("Файлы диалогов_/", None, 1)]
    rows = [dict(download_name=n) for n in ("A.txt", "a.txt", "CON", "a/b", "ё", "е\u0308")]
    names = same("project_archive_names", entries, rows, True, 120)
    assert all(n.startswith("Файлы диалогов__/") for n in names)
    assert len({n.lower() for n in names}) == len(names)
    a, b = "a" * 32, "b" * 32
    assert same("project_selection", [a, b, a], 2, False) is None
    assert same("project_selection", ["chat-" + a] * 2, 1, True) == ["chat-" + a]
    for ids in ([a, b], [a + "\n"], [a.upper()], [], ["x" + a], ["chat-" + a]):
        for chat in (True, False):
            same("project_selection", ids, 4, chat)


def test_search_visibility_page_limit_and_breadcrumb():
    rows = [dict(id=str(n), user_id=n, download_name="Straße", size=n * 3) for n in range(6)]
    items = []
    same("project_chat_matches", items, rows, "ss", lambda uid, mid: uid % 2, "chats", 1)
    assert [row["path"] for row in items] == ["chats/chat-1", "chats/chat-3"]
    same("project_search_page", items, 1, {"pending": 0, "failed": 1})
    same("project_search_page", [], 2, {"pending": 0, "failed": 0})
    same("project_chat_folder", items, rows, "chats")
    root = dict(id="1", name="проект", parent_id=None)
    leaf = dict(id="2", name="отчёт", parent_id="1")
    assert same("project_breadcrumb", leaf, "a", lambda pid, key: root)["label"] == "проект/отчёт"
    for name in ("X.DoCx", "README", "текст.markdown", "A.html"):
        same("project_file_kind", name, "text/plain", {".docx"}, {}, {".txt"})


def test_trash_structural_groups_before_access_and_totals_after_access():
    rows = [dict(id="r", root_id="r", name="Папка", deleted=10, media_id=None, size=None),
            dict(id="x", root_id="gone", media_id="1", size=12),
            dict(id="c", root_id="r", media_id="1", size=7),
            dict(id="b", root_id="b", name="Файл", deleted=9, media_id="2", size=None)]
    groups = same("project_trash_groups", rows)
    assert groups == [[rows[0], rows[2]], [rows[3]]]
    entries = same("project_trash_cards", groups)["items"]
    assert entries[0]["bytes"] == 7 and entries[1]["files"] == 1
