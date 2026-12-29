"""Входные адреса, служебные заголовки и параметры поиска."""

from studio_native import core


def test_playlist_uses_canonical_address_and_validated_list_id(golden):
    hosts = {"www.youtube.com", "youtube.com"}
    url = "https://youtu.be/abcd1234ABC?list=PL%2D21&list=PL22#fragment"
    assert core.youtube_link(url, hosts) == "abcd1234ABC"
    assert golden(core.playlist_command, url, hosts, "yt-dlp")[-1] == "https://www.youtube.com/playlist?list=PL-21"
    for url in ["https://[x", "https://example.org/?list=PL123", "https://youtube.com/?list=abc%26",
                "https://youtube.com/?list=%0A", "ftp://youtu.be/?list=abc"]:
        golden(core.playlist_command, url, hosts, "yt-dlp")
        assert core.youtube_link(url, hosts) is None
    assert core.youtube_link(None, hosts) is None
    assert set(golden(core.web_environment, "deno", "cache", None)) == {"PATH", "LANG", "HOME", "DENO_DIR", "XDG_CACHE_HOME"}


def test_file_types_and_page_requests(golden):
    golden(core.exa_search_request, "что нового", 7)
    assert core.exa_page_request("HTTPS://example.org/a", 40) == {'urls': ['HTTPS://example.org/a'], 'text': {'maxCharacters': 40}}
    for url in ["ftp://example.org", "https://[bad", "text", "https:only"]:
        golden(core.exa_page_request, url, 40)
    assert core.web_model_text({"text": "Итог"}, "ошибка") == 'Итог'
    assert core.web_model_text({"text": "Итог", "error": "пусто"}, "ошибка") == 'Ошибка инструмента: пусто\nошибка'
    assert core.page_content_type("Text/HTML ; charset=utf-8", "IDENTITY", False) == "text/html"
    assert core.page_content_type("application/octet-stream", "identity", True) == 'application/octet-stream'
    golden(core.page_content_type, "application/octet-stream", "identity", False)
    golden(core.page_content_type, "text/plain", "identity", True)
    golden(core.page_content_type, "text/plain", "gzip", False)
