from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args), (name, args)
    return result


def test_history_cursor_arguments_with_equal_timestamps():
    for newer in (None, (123., "x")):
        for older in ((None, None), (123., None), (123., "y")):
            sql, args = same("history_cursor", ("images", "id, created", " AND tag = ?"), 1,
                             ["tag"], *older, newer, 15)
            assert sql.count("?") == len(args)


def test_hidden_record_sources_and_heartbeat():
    for seen in (None, 39.9, 40, 100):
        row = dict(screen_lock=1, seen=seen, screen_lock_timeout=30)
        same("lock_expired", row, 100., 30)
    for selected in ([], ["*"], ["ocr", "chat"], ["chat", "translate"], ["future"]):
        closed = same("lock_selection", selected, ("chat", "ocr", "translate"))
        for translations in (False, True):
            sub, args = same("hidden_records", 7, closed, translations)
            assert sub.count("?") == len(args)
            same("job_queries", "scans", "id, name", 3, 4, sub)


def test_cursor_and_query_parameters_keep_user_text_out_of_sql():
    cursor = SimpleNamespace(created=100., item="abc", part="def")
    for previous in (None, cursor):
        for hidden in ([], ["ocr"], ["chat", "translate"]):
            for interval in ((None, 15.), (0., None), (None, None)):
                for project in (None, "project'"):
                    body = SimpleNamespace(before=previous, project_id=project, section="chat", model="model'?")
                    match = "keyword" if project else ""
                    prior, sql, args = same("search_queries", 4, body, match, False, hidden, interval,
                                            ("known", "trash = ? OR trash = ?", "visible"))
                    for query in filter(bool, (sql, prior)):
                        assert query.count("?") == len(args)
                        assert "model'" not in query and "project'" not in query and "keyword" not in query
                    assert (prior is not None) == (previous is not None)
    titles = dict(chat=("chats", "title"), photo=("images", "prompt"), translate=("translations", "name"))
    for section in titles:
        same("search_detail_query", section, 3, titles, {"photo": "media_id"})
