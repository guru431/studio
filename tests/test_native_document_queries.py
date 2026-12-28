"""Сверка параметров SQL для повторов, очередей и представления переводов."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    native = getattr(core, name)(*args)
    assert native == getattr(reference, name)(*args)
    return native


def test_scan_queries_keep_parameters_and_do_not_reset_sent_text():
    running = ("queued", "working", "cancelling")
    sid = "a' OR 1"
    for ids in ([], [sid], [sid, "b"]):
        sql, args = same("scan_pending_query", 1, running, ids)
        assert sql.count("?") == len(args) and sid not in sql
        same("scan_progress_query", ids)
    for uid in (None, 42):
        same("scan_occupancy_query", uid, running)
        same("scan_retry_query", sid, uid)
    pages = [{"state": "failed", "n": 3}, {"state": "waiting", "n": 5}]
    for att in (None, "id"):
        requests = same("scan_retry_updates", sid, pages, {"attachment_id": att, "state": "done"}, "очередь")
        assert requests[0][1] == [sid, 3, 5]
        assert requests[1][1] == ["очередь", 1, sid]
        if att:
            assert "message_id IS NULL" in requests[2][0]
        else:
            assert len(requests) == 2


def test_translation_and_index_queries_preserve_filters():
    columns = same("translation_columns", "protected", 10)
    assert columns.count("substr(") == 2 and "o.deleted IS NULL" in columns
    for kinds in (("text",), ("file", "photo"), ("quoted'kind",)):
        for count in (False, True):
            sql, args = same("translation_queue_query", 1, kinds, count)
            assert sql.count("?") == len(args) and "quoted" not in sql
    for kind in ("text", "file", "photo"):
        for start in (0, 3):
            _, args = same("translation_parts_query", "tid", kind, start)
            assert args[0] is (kind == "photo" or start == 0)
    index = same("knowledge_index_queries")
    assert "attachment_id IS NULL" in index["missing"]
    for sql in index.values():
        assert "u.disabled=0" in sql and "b.deleted IS NULL" in sql
    for by_base in (False, True):
        same("knowledge_document_query", "id", by_base)
