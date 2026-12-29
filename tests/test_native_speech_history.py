"""Озвучка ответов, заголовки и диапазоны фрагментов речи."""
from types import SimpleNamespace

from studio_native import core


def test_speech_query_scope_and_cleaner_history(golden):
    golden(core.speech_origin, 2, "message")
    for kind in ("srvllm", "api"):
        golden(core.speech_latest, 3, SimpleNamespace(id=1, kind=kind), "m", "COALESCE(queued, created)")
    for before, ident in ((None, None), (1., None), (1., "x")):
        golden(core.speech_chat_query, 9, before, ident, 10)
    for context in (True, False):
        for used in (None, 0, 1):
            golden(core.speech_translation_routed, dict(connection_id=4, has_context=context, cleaner_used=used))
    refusal = {"code": "private"}
    for rows in ([], [{"url": "external"}], [{"url": "external"}, {"url": "internal"}]):
        golden(core.speech_source_refusal, rows, refusal, "mcp", "выбор", lambda url: url == "external")


def test_speech_edit_and_range(golden):
    row = dict(id="r", text="текст", media_id="mp3")
    fields = ("другой", None, "m", "v", "голос", "ru", {"tool": "tts"}, 90)
    golden(core.speech_patch, row, ["text"], fields, "жду", 5.)
    for spec in (None, "bytes=1-2", "bytes=-1", "bytes=99-"):
        golden(core.speech_part, b"abcd", ".mp3", spec)
        golden(core.speech_part, b"", ".wav", spec)
    golden(core.speech_download_headers, "имя/файла", 40, "wav")


def test_cached_limits_keep_server_scope():
    conn = SimpleNamespace(id=7, kind="srvllm", s06=False, base_url="https://example.test")
    cache = {}
    key, value = core.speech_cached_limits(conn, None, cache, 10., 5, int, 60)
    assert value is None and key == (7, conn.base_url)
    core.speech_store_limits(cache, key, 503, {}, 30, int, 60, 10.)
    assert not cache
    core.speech_store_limits(cache, key, 200, {"max_seconds": 50}, 30, int, 60, 10.)
    assert core.speech_cached_limits(conn, None, cache, 14., 5, int, 60) == (None, 50)
    assert core.speech_cached_limits(conn, None, cache, 15., 5, int, 60) == (key, None)
    assert core.speech_cached_limits(conn, 100, cache, 14., 5, int, 60) == (None, 100)


def test_transcript_headers_and_files():
    headers = {"x-studio-name": "a.mp3", "x-studio-language": "%20ru", "x-studio-model": "default",
               "x-studio-connection": "3", "x-studio-model-encoded": "new%20model", "content-length": "123"}
    assert core.transcript_headers(headers) == ("ru", 3, "new model")
    assert core.transcript_file_info(headers, 30, {".mp3": "audio/mpeg"}) == ('a.mp3', 'audio/mpeg', 123, '')
    assert core.transcript_payload([{"text": "речь"}], []) == b'{"segments": [{"text": "\xd1\x80\xd0\xb5\xd1\x87\xd1\x8c"}], "raw": []}'
    row = {}
    core.transcript_response(row, [], [{"id": "test"}])
    assert row == {"segments": [], "files": [{"id": "test"}]}


def test_transcript_patches_rebuild_search_and_undo_saved_changes(golden):
    rows = [{"start": 1., "end": 2., "speaker": "A", "text": "old"}]
    changes = {"texts": {"0": "слова"}, "speakers": {}, "names": {"A": "Лена"}}
    shown, saved, text = golden(core.transcript_patch, {"edits": None}, rows, changes, "<", ">")
    assert shown[0]["speaker"] == "Лена" and shown[0]["original"] == "old" and "слова" in text
    clear = {"texts": {"0": None}, "speakers": {}, "names": {"A": None}}
    shown, saved, text = golden(core.transcript_patch, {"edits": saved}, rows, clear, "<", ">")
    assert saved is None and not shown[0]["edited"] and "old" in text
