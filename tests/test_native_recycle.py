"""Паритет корзины и «Хранилища» на уже отобранных строках."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_recycle_items_group_by_kind_chat_and_exact_timestamp():
    rows = [
        (("speeches", "speech", "a", " \n\t", "Озвучка", True), "c", 1.25, 2**62),
        (("speeches", "speech", "b", "Другое", "Озвучка", True), "c", 1.25, 2**62),
        (("speeches", "speech", "d", "🙂\x1cе  ё", "Озвучка", True), "c", 1.251, 2),
        (("chats", "chat", "c", "  А\nБ  ", "Диалог", False), "c", 1.25, 0),
        (("images", "photo", "i", " \u00a0🙂🙂🙂🙂 ", "Картинка", True), "i", 1.25, 9),
    ]
    result = core.recycle_items(iter(rows), 4)
    assert result == reference.recycle_items(iter(rows), 4)
    assert [item["id"] for item in result] == ["d", "a", "c", "i"]
    assert [item["title"] for item in result] == ["🙂 е…", "Озвучка", "  А\nБ  ", "🙂🙂🙂🙂"]
    assert result[1]["title_default"] and result[1]["bytes"] == 2**63


def test_recycle_storage_global_limit_and_section_totals():
    rows = [
        (("chats", "chat", "a", None, "Диалог", False), 4),
        (("mcp_photo", "photo", "b", " а\nb ", "Картинка", True), 6),
        (("images", "photo", "c", "в", "Картинка", True), 4),
    ]
    counts = [("chat", 1, 0), ("photo", 1, 2**62), ("photo", 2, 2**62), ("video", 0, 0)]
    failures = [("photo", 0), ("video", 3)]
    result = core.recycle_storage(rows, counts, failures, 80, 2)
    assert result == reference.recycle_storage(rows, counts, failures, 80, 2)
    assert [item["id"] for item in result["heaviest"]] == ["b", "a"]
    assert all("title_default" not in item for item in result["heaviest"])
    assert result["trash"] == {"chat": {"count": 1, "bytes": 0}, "photo": {"count": 3, "bytes": 2**63}}
    assert result["failed"] == {"video": 3}
