from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args), (name, args)
    return result


def test_activity_and_history_filters_use_parameters():
    same("active_accounts", {"images": ("working", "queued"), "speeches": ("running",)}, {"z", "a"}, 2.)
    tables = {"photo": "images", "ocr": "scans", "translate": "translations"}
    for hidden in ({"chat"}, {"translate", "chat"}, {"ocr", "photo"}, frozenset()):
        for ident in ("", "user-input"):
            for _, counts, items, values in same("history_queries", 4, hidden, ident, tables):
                assert "user-input" not in items
                assert counts.count("?") == items.count("?") - 1 == len(values)
    same("visible_jobs", [{"section": k} for k in tables], {"ocr"})
    for lib in (core, reference):
        item = {"section": "photo"}
        lib.job_results(item, "", [("id", None)])
        assert item["results"] == [{"name": "photo", "id": "id"}] and "result_text" not in item


def test_storage_projection_and_file_scope():
    for group in ("", "album", "id"):
        kind = SimpleNamespace(table="images", group=group, live=" AND visible=1", column="id",
                               files="SELECT media_id FROM images WHERE id=:id")
        same("trash_query", kind, "", " AND id NOT IN (?)")
        same("storage_queries", kind, " AND t.id <> 1", "")
    refs = {"chat": ("attachments", ("media_id",), " AND live")}
    extra = {"chat": [("files", ("media_id", "source_id"), "")]}
    for sections in ([], ["future"], ["chat", "unknown"]):
        same("takeout_media_query", sections, refs, extra, "SELECT user_id, media_id FROM protected")
    for impl in (core, reference):
        rows = [{"id": "1", "mime": "x"}, {"id": "2", "mime": "y"}]
        assert impl.takeout_filenames(rows, {"x": ".jpg"}, {}) == {"1": "files/1.jpg", "2": "files/2.bin"}
