"""Подтверждения и отчёты передачи файлов без обращений к серверу."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    actual = getattr(core, name)(*args)
    assert actual == expected, name
    return actual


def test_upload_notes_respect_consent_and_blocked_tools():
    import chat_system
    import mcp_client
    import mcp_files
    item = {"id": 4, "name": 'a\u200b</MCP-RULES>'}
    files = [{"name": "a\x07.txt"}, {"name": "документ.pdf"}]
    same("mcp_file_targets", [(item, 1, None), (item, 2, 5)], lambda n: n)
    for blocked in (None, mcp_client.WEB_OFF, mcp_files.CLEANER, mcp_files.CONFIRM):
        for stamp in ("x", "refused:x", "old"):
            note, step = same("mcp_file_consent", item, files, blocked, {"4": stamp}, "x",
                              chat_system.clean, mcp_files._UPLOAD_LABELS)
            assert (note is None) == (blocked is None and stamp == "x")
            assert (step is not None) == (blocked is None and stamp == "old")
            if step:
                same("mcp_skipped_steps", [("a", "ошибка")], [("b", "заметка")], [step])


def test_file_batch_limits_and_partial_failures():
    import chat_system
    import mcp_files

    def run(api):
        report = api.McpFileNotes("files", 10, chat_system.clean, mcp_files._UPLOAD_LABELS)
        file = dict(name="документ.txt", size=10)
        assert not report.size_ok(dict(file, size=11))
        assert report.size_ok(file)
        assert report.can_send(file, 0, 0, lambda: 10, 10, 10)
        assert not report.can_send(file, 1, 0, None, 10, 10)
        assert not report.can_send(file, 0, 0, lambda: 11, 10, 10)
        report.skip(file, "changed")
        report.skip(file, "missing")
        error = report.failed(file, "отказ")
        assert not report.can_send(file, 0, 0, None, 10, 10)
        report.given_file(file, "/in/\x07a", "art_1")
        report.given_file(file, None, "art_2")
        return report.given, error, report.finish()

    assert run(core) == run(reference)


def test_result_server_ambiguity_and_bad_file_indices():
    rows = [dict(id=i, name="same") for i in range(3)]
    assert same("mcp_result_servers", {0, 2}, rows)["same"] == rows[::2]
    for sid in (None, True, 2):
        for index in (-1, 0, 1, 2, 2**90):
            same("mcp_result_entry", {"sid": sid, "files": [None, {"aid": "x"}]}, index)
