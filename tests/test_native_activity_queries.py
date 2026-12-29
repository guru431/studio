from types import SimpleNamespace

from studio_native import core


def test_activity_and_history_filters_use_parameters(golden):
    golden(core.active_accounts, {"images": ("working", "queued"), "speeches": ("running",)}, {"z", "a"}, 2.)
    tables = {"photo": "images", "ocr": "scans", "translate": "translations"}
    for hidden in ({"chat"}, {"translate", "chat"}, {"ocr", "photo"}, frozenset()):
        for ident in ("", "user-input"):
            for _, counts, items, values in golden(core.history_queries, 4, hidden, ident, tables):
                assert "user-input" not in items
                assert counts.count("?") == items.count("?") - 1 == len(values)
    assert core.visible_jobs([{"section": k} for k in tables], {"ocr"}) == [{'section': 'photo'}, {'section': 'translate'}]
    item = {"section": "photo"}
    core.job_results(item, "", [("id", None)])
    assert item["results"] == [{"name": "photo", "id": "id"}] and "result_text" not in item


def test_storage_projection_and_file_scope(golden):
    for group in ("", "album", "id"):
        kind = SimpleNamespace(table="images", group=group, live=" AND visible=1", column="id",
                               files="SELECT media_id FROM images WHERE id=:id")
        golden(core.trash_query, kind, "", " AND id NOT IN (?)")
        golden(core.storage_queries, kind, " AND t.id <> 1", "")
    refs = {"chat": ("attachments", ("media_id",), " AND live")}
    extra = {"chat": [("files", ("media_id", "source_id"), "")]}
    for sections in ([], ["future"], ["chat", "unknown"]):
        golden(core.takeout_media_query, sections, refs, extra, "SELECT user_id, media_id FROM protected")
    rows = [{"id": "1", "mime": "x"}, {"id": "2", "mime": "y"}]
    assert core.takeout_filenames(rows, {"x": ".jpg"}, {}) == {"1": "files/1.jpg", "2": "files/2.bin"}
