"""Входные адреса, служебные заголовки и параметры поиска."""
import pytest

from studio_native import core, reference


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected
    return result


def error(name, *args):
    with pytest.raises(ValueError) as expected:
        getattr(reference, name)(*args)
    with pytest.raises(ValueError) as actual:
        getattr(core, name)(*args)
    assert actual.value.args == expected.value.args


def test_playlist_uses_canonical_address_and_validated_list_id():
    hosts = {"www.youtube.com", "youtube.com"}
    url = "https://youtu.be/abcd1234ABC?list=PL%2D21&list=PL22#fragment"
    assert same("youtube_link", url, hosts) == "abcd1234ABC"
    assert same("playlist_command", url, hosts, "yt-dlp")[-1] == "https://www.youtube.com/playlist?list=PL-21"
    for url in ["https://[x", "https://example.org/?list=PL123", "https://youtube.com/?list=abc%26",
                "https://youtube.com/?list=%0A", "ftp://youtu.be/?list=abc"]:
        error("playlist_command", url, hosts, "yt-dlp")
        assert same("youtube_link", url, hosts) is None
    assert same("youtube_link", None, hosts) is None
    assert set(same("web_environment", "deno", "cache", None)) == {"PATH", "LANG", "HOME", "DENO_DIR", "XDG_CACHE_HOME"}


def test_file_types_and_page_requests():
    same("exa_search_request", "что нового", 7)
    same("exa_page_request", "HTTPS://example.org/a", 40)
    for url in ["ftp://example.org", "https://[bad", "text", "https:only"]:
        error("exa_page_request", url, 40)
    same("web_model_text", {"text": "Итог"}, "ошибка")
    same("web_model_text", {"text": "Итог", "error": "пусто"}, "ошибка")
    assert same("page_content_type", "Text/HTML ; charset=utf-8", "IDENTITY", False) == "text/html"
    same("page_content_type", "application/octet-stream", "identity", True)
    error("page_content_type", "application/octet-stream", "identity", False)
    error("page_content_type", "text/plain", "identity", True)
    error("page_content_type", "text/plain", "gzip", False)
