"""Озвучка ответов, заголовки и диапазоны фрагментов речи."""
from types import SimpleNamespace

from studio_native import core, reference


def same(fn, *args):
    out = getattr(core, fn)(*args)
    assert out == getattr(reference, fn)(*args)
    return out


def test_speech_query_scope_and_cleaner_history():
    same("speech_origin", 2, "message")
    for kind in ("srvllm", "api"):
        same("speech_latest", 3, SimpleNamespace(id=1, kind=kind), "m", "COALESCE(queued, created)")
    for before, ident in ((None, None), (1., None), (1., "x")):
        same("speech_chat_query", 9, before, ident, 10)
    for context in (True, False):
        for used in (None, 0, 1):
            same("speech_translation_routed", dict(connection_id=4, has_context=context, cleaner_used=used))
    refusal = {"code": "private"}
    for rows in ([], [{"url": "external"}], [{"url": "external"}, {"url": "internal"}]):
        same("speech_source_refusal", rows, refusal, "mcp", "выбор", lambda url: url == "external")


def test_speech_edit_and_range():
    row = dict(id="r", text="текст", media_id="mp3")
    fields = ("другой", None, "m", "v", "голос", "ru", {"tool": "tts"}, 90)
    same("speech_patch", row, ["text"], fields, "жду", 5.)
    for spec in (None, "bytes=1-2", "bytes=-1", "bytes=99-"):
        same("speech_part", b"abcd", ".mp3", spec)
        same("speech_part", b"", ".wav", spec)
    same("speech_download_headers", "имя/файла", 40, "wav")


def test_cached_limits_keep_server_scope():
    conn = SimpleNamespace(id=7, kind="srvllm", s06=False, base_url="https://example.test")
    for module in (core, reference):
        cache = {}
        key, value = module.speech_cached_limits(conn, None, cache, 10., 5, int, 60)
        assert value is None and key == (7, conn.base_url)
        module.speech_store_limits(cache, key, 503, {}, 30, int, 60, 10.)
        assert not cache
        module.speech_store_limits(cache, key, 200, {"max_seconds": 50}, 30, int, 60, 10.)
        assert module.speech_cached_limits(conn, None, cache, 14., 5, int, 60) == (None, 50)
        assert module.speech_cached_limits(conn, None, cache, 15., 5, int, 60) == (key, None)
        assert module.speech_cached_limits(conn, 100, cache, 14., 5, int, 60) == (None, 100)


def test_transcript_headers_and_files():
    headers = {"x-studio-name": "a.mp3", "x-studio-language": "%20ru", "x-studio-model": "default",
               "x-studio-connection": "3", "x-studio-model-encoded": "new%20model", "content-length": "123"}
    assert same("transcript_headers", headers) == ("ru", 3, "new model")
    same("transcript_file_info", headers, 30, {".mp3": "audio/mpeg"})
    same("transcript_payload", [{"text": "речь"}], [])
    for lib in (core, reference):
        row = {}
        lib.transcript_response(row, [], [{"id": "test"}])
        assert row == {"segments": [], "files": [{"id": "test"}]}


def test_transcript_patches_rebuild_search_and_undo_saved_changes():
    rows = [{"start": 1., "end": 2., "speaker": "A", "text": "old"}]
    changes = {"texts": {"0": "слова"}, "speakers": {}, "names": {"A": "Лена"}}
    shown, saved, text = same("transcript_patch", {"edits": None}, rows, changes, "<", ">")
    assert shown[0]["speaker"] == "Лена" and shown[0]["original"] == "old" and "слова" in text
    clear = {"texts": {"0": None}, "speakers": {}, "names": {"A": None}}
    shown, saved, text = same("transcript_patch", {"edits": saved}, rows, clear, "<", ">")
    assert saved is None and not shown[0]["edited"] and "old" in text
