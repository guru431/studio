from types import SimpleNamespace

from studio_native import core


def test_history_cursor_arguments_with_equal_timestamps(golden):
    for newer in (None, (123., "x")):
        for older in ((None, None), (123., None), (123., "y")):
            sql, args = golden(core.history_cursor, ("images", "id, created", " AND tag = ?"), 1,
                             ["tag"], *older, newer, 15)
            assert sql.count("?") == len(args)


def test_hidden_record_sources_and_heartbeat(golden):
    for seen in (None, 39.9, 40, 100):
        row = dict(screen_lock=1, seen=seen, screen_lock_timeout=30)
        golden(core.lock_expired, row, 100., 30)
    for selected in ([], ["*"], ["ocr", "chat"], ["chat", "translate"], ["future"]):
        closed = golden(core.lock_selection, selected, ("chat", "ocr", "translate"))
        for translations in (False, True):
            sub, args = golden(core.hidden_records, 7, closed, translations)
            assert sub.count("?") == len(args)
            golden(core.job_queries, "scans", "id, name", 3, 4, sub)


def test_cursor_and_query_parameters_keep_user_text_out_of_sql(golden):
    cursor = SimpleNamespace(created=100., item="abc", part="def")
    for previous in (None, cursor):
        for hidden in ([], ["ocr"], ["chat", "translate"]):
            for interval in ((None, 15.), (0., None), (None, None)):
                for project in (None, "project'"):
                    body = SimpleNamespace(before=previous, project_id=project, section="chat", model="model'?")
                    match = "keyword" if project else ""
                    prior, sql, args = golden(core.search_queries, 4, body, match, False, hidden, interval,
                                            ("known", "trash = ? OR trash = ?", "visible"))
                    for query in filter(bool, (sql, prior)):
                        assert query.count("?") == len(args)
                        assert "model'" not in query and "project'" not in query and "keyword" not in query
                    assert (prior is not None) == (previous is not None)
    titles = dict(chat=("chats", "title"), photo=("images", "prompt"), translate=("translations", "name"))
    for section in titles:
        golden(core.search_detail_query, section, 3, titles, {"photo": "media_id"})
