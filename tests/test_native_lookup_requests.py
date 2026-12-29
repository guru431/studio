from datetime import date
from types import SimpleNamespace

from studio_native import core


def test_links_must_come_from_chat_or_results(golden):
    hosts = {"www.youtube.com", "youtube.com"}
    url = "https://example.org/a?utm_source=a"
    known = {"https://example.org/a": url, "video": "https://youtu.be/abcd1234XYZ"}
    for kind, value in (("youtube", "https://www.youtube.com/watch?v=abcd1234XYZ"),
                        ("youtube", "https://youtu.be/abcd0000XYZ"), ("youtube", "bad"),
                        ("page", "https://example.org/a#text"), ("page", "https://example.org/b"), ("search", "word")):
        for links in (None, {}, known):
            golden(core.web_destination, kind, value, links, hosts)
    for page in ("https://example.org/a#top", "ftp://example.org", "http://example.org/" + "я"*20):
        golden(core.research_page, page, 25)
    golden(core.youtube_command, "yt-dlp", "abcd1234XYZ")


def test_video_overview_only_exposes_available_languages_and_sizes(golden):
    data = {"title": "Title", "uploader": "Uploader", "subtitles": {"ru": [], "live_chat": []},
            "formats": [None, {"height": True}, {"height": 720}, {"height": 720}, {"height": -1}],
            "automatic_captions": {"fr": [{}], "en": [None, {"url": "private?tlang=en"}]}}
    result = golden(core.video_overview, data, "https://example.org/")
    assert result["quality"] == [720] and result["translated"] == ["en"]
    assert "private" not in repr(result)
    golden(core.video_overview, {}, "https://example.org/")


def test_catalogue_and_date_queries(golden):
    for value in ("0", "09", "1", "99", "100", "12345678", "123456789", "+1", "١", "", "2/"):
        golden(core.reference_limit, "books", ["books"], 10, value)
        golden(core.gutenberg_download, value)
    assert core.reference_limit("books", ["movies"], 4, "1") is None
    day = date(2026, 11, 25)
    for args in ((None, None, None), (day, None, None), (day, day, "id")):
        golden(core.rates_params, *args)


def test_reference_mts_requests(golden):
    from reference_tools import Query
    for value in ("", " a\t", "x y", "x\x7f", "текст"):
        golden(core.mts_credential, value)
    codes = SimpleNamespace(COUNTRY_CODES={"Испания": "ES"}, BLOCK_CODES={}, ERROR_CODES={}, HTTP_STATUS={200: "ok"})
    for action in ("country", "http", "block-codes", "codes", "balance"):
        golden(core.mts_directory, action, "es", codes)
    golden(core.mts_headers, "personal-status", "70000000000")
    assert core.mts_headers("balance", "70000000000") == {}
    golden(core.mts_requests, "bulk", Query(number="70000000000;70000000001"), None)
    golden(core.mts_requests, "balance", Query(number="70000000001"), None)
