from datetime import date
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args), (name, args)
    return result


def test_links_must_come_from_chat_or_results():
    hosts = {"www.youtube.com", "youtube.com"}
    url = "https://example.org/a?utm_source=a"
    known = {"https://example.org/a": url, "video": "https://youtu.be/abcd1234XYZ"}
    for kind, value in (("youtube", "https://www.youtube.com/watch?v=abcd1234XYZ"),
                        ("youtube", "https://youtu.be/abcd0000XYZ"), ("youtube", "bad"),
                        ("page", "https://example.org/a#text"), ("page", "https://example.org/b"), ("search", "word")):
        for links in (None, {}, known):
            same("web_destination", kind, value, links, hosts)
    for page in ("https://example.org/a#top", "ftp://example.org", "http://example.org/" + "я"*20):
        same("research_page", page, 25)
    same("youtube_command", "yt-dlp", "abcd1234XYZ")


def test_video_overview_only_exposes_available_languages_and_sizes():
    data = {"title": "Title", "uploader": "Uploader", "subtitles": {"ru": [], "live_chat": []},
            "formats": [None, {"height": True}, {"height": 720}, {"height": 720}, {"height": -1}],
            "automatic_captions": {"fr": [{}], "en": [None, {"url": "private?tlang=en"}]}}
    result = same("video_overview", data, "https://example.org/")
    assert result["quality"] == [720] and result["translated"] == ["en"]
    assert "private" not in repr(result)
    same("video_overview", {}, "https://example.org/")


def test_catalogue_and_date_queries():
    for value in ("0", "09", "1", "99", "100", "12345678", "123456789", "+1", "١", "", "2/"):
        same("reference_limit", "books", ["books"], 10, value)
        same("gutenberg_download", value)
    same("reference_limit", "books", ["movies"], 4, "1")
    day = date(2026, 11, 25)
    for args in ((None, None, None), (day, None, None), (day, day, "id")):
        same("rates_params", *args)


def test_reference_mts_requests():
    from reference_tools import Query
    for value in ("", " a\t", "x y", "x\x7f", "текст"):
        same("mts_credential", value)
    codes = SimpleNamespace(COUNTRY_CODES={"Испания": "ES"}, BLOCK_CODES={}, ERROR_CODES={}, HTTP_STATUS={200: "ok"})
    for action in ("country", "http", "block-codes", "codes", "balance"):
        same("mts_directory", action, "es", codes)
    same("mts_headers", "personal-status", "70000000000")
    same("mts_headers", "balance", "70000000000")
    same("mts_requests", "bulk", Query(number="70000000000;70000000001"), None)
    same("mts_requests", "balance", Query(number="70000000001"), None)
