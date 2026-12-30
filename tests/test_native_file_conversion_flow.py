"""Последовательность конвертаций, границы MCP и проверка ответов справочных служб."""
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from studio_native import core


def test_djvu_combines_pages_only_if_the_book_has_text():
    for text in (b" \n", b"book"):
        data = [("book.djv", b"source")]
        plan = core.FileConversion("convert", data, {"target": "pdf"}, set(), {}, PurePosixPath)
        assert plan.step(data, None) == (b"source", ".djvu", ".txt")
        if not text.strip():
            assert plan.step(data, text) is None
            assert plan.action == "convert" and plan.suffix == ".djvu"
            assert data == [("source.djvu", b"source")]
        else:
            assert plan.step(data, text) == (b"source", ".djvu", ".images.pdf")
            assert plan.step(data, b"pages") is None
            assert plan.action == "djvu_layer" and plan.suffix == ".pdf"
            assert data == [("book.pdf", b"pages"), ("source.txt", b"book")]


def test_document_batch_converts_in_order_and_keeps_first_extension():
    data = [("a.doc", b"1"), ("b.xlsm", b"2"), ("c.fb2.zip", b"3")]
    plan = core.FileConversion("compare", data, {}, set(), {".doc": ".docx"}, PurePosixPath)
    assert plan.step(data, None) == (b"1", ".doc", ".docx")
    assert plan.step(data, b"docx") == (b"3", "c.fb2.zip", "fb2")
    assert plan.step(data, b"fb2") is None
    assert data == [("source.docx", b"docx"), ("source.xlsx", b"2"), ("source.fb2", b"fb2")]
    assert plan.suffix == ".docx"


def test_file_rpc_rechecks_session_only_for_completed_results():
    calls = []

    def request(method):
        raw = ('{"id":7,"method":"' + method + '","jsonrpc":"2.0"}').encode()
        return core.file_rpc_request(raw, "v", {}, list, "session", calls.append, None)

    assert request("ping") == ({"jsonrpc": "2.0", "id": 7, "result": {}}, None)
    response, invocation = request("tools/call")
    assert invocation is None and response["error"]["code"] == -32602
    assert calls == ["session"]
    assert core.file_rpc_failure(7, SimpleNamespace(status_code=423)) is None
    assert core.file_rpc_failure(7, SimpleNamespace(status_code=503))["result"]["isError"]
    assert core.file_rpc_access("1", "https://example.test/", "https://example.test") is None
    assert core.file_rpc_access("1", "https://other.example.test", "https://example.test") == 403
    assert core.file_rpc_access(None, "", "") == 404


def test_web_redirect_is_handled_before_decoding_content():
    response = SimpleNamespace(status_code=302, headers={"location": "/next#fragment"})
    url = "https://example.test/first"
    assert core.web_page_response(url, response, {302}, False) == ("https://example.test/next", None)
    response.status_code = 200
    response.raise_for_status = lambda: None
    response.headers = {"content-type": "text/plain", "content-encoding": "gzip"}
    with pytest.raises(ValueError, match="encoding"):
        core.web_page_response(url, response, {302}, False)


def test_web_feed_allows_xml_only_for_subscriptions_and_refuses_compression():
    response = SimpleNamespace(status_code=200, raise_for_status=lambda: None,
                               headers={"content-type": "Application/Atom+XML ; charset=UTF-8"})
    args = "https://example.test/news", response, {302}, False
    with pytest.raises(ValueError):
        core.web_page_response(*args)
    feeds = {"application/atom+xml"}
    assert core.web_page_response(*args, feeds) == (None, "application/atom+xml")
    response.headers["content-encoding"] = "gzip"
    with pytest.raises(ValueError, match="encoding"):
        core.web_page_response(*args, feeds)


def test_web_video_cleanup_only_removes_matching_work_files(tmp_path):
    prefix = "d" * 32
    own = tmp_path / (prefix + ".ru.vtt")
    foreign = tmp_path / ("c" * 32 + ".ru.vtt")
    for path in (own, foreign):
        path.write_text("test", encoding="utf-8")
    with pytest.raises(ValueError):
        core.web_video_cleanup(tmp_path, "*")
    assert own.exists() and foreign.exists()
    core.web_video_cleanup(tmp_path, prefix)
    assert not own.exists() and foreign.exists()


def test_catalogue_rejects_mismatched_downloads_and_keeps_only_redirect_limits():
    blob = b"%PDF-1.6"
    assert core.catalogue_checked_file("pdf", b"PK", lambda *a: [("book.pdf", blob)]) == ("pdf", blob)
    for entries in [[("book.pdf", b"<html>")], [("a.txt", blob)], [("a.pdf", blob), ("b.pdf", blob)]]:
        with pytest.raises(ValueError):
            core.catalogue_checked_file("pdf", b"PK", lambda *a: entries)
    redirect = SimpleNamespace(is_redirect=True, headers={"location": "/next"})
    route = core.catalogue_response_route("https://example.test/book", redirect, True, 2, 1024)
    assert route == ("https://example.test/next", {"download": True, "limit": 1024, "redirects": 1})


def test_reference_directory_checks_admin_before_lookup_or_transport():
    calls = []
    tools = SimpleNamespace(ADMIN={"list"}, directory=lambda *a: calls.append(a))

    def deny(request):
        raise PermissionError()

    with pytest.raises(PermissionError):
        core.reference_mobile("list", SimpleNamespace(query="query"), None, "", tools, deny, (None, None, None))
    assert not calls


def test_search_fallback_obeys_the_live_web_switch():
    assert core.web_search_fallback("query", None, 10, 2048, object(), lambda: False) == (None, False)
    assert core.web_search_fallback("query", None, 10, 2048, object(), lambda: True) == (None, True)
    assert core.web_search_fallback("query", None, 10, 2048, None, None) == (None, False)


def test_catalogue_replay_uses_the_same_owner_and_skips_new_targets():
    replayed = []

    def recall(uid, code, torrent):
        replayed.append((uid, code, torrent))
        return []

    query = SimpleNamespace(search_id="123456789abc")
    saved, sources, jobs = core.catalogue_search_plan(7, query, True, (), "", recall)
    assert replayed == [(7, query.search_id, True)]
    assert saved["search_id"] == query.search_id
    assert sources is None and not jobs


def test_searchable_pdf_keeps_the_file_when_no_text_is_recognized():
    def scan(name, raw):
        raise ValueError("scan")

    docs = SimpleNamespace(DocumentError=ValueError, extract=scan, SCAN="scan")
    assert core.file_searchable_output(b"pdf", docs, list) == [
        ("searchable.pdf", b"pdf"), ("searchable.txt", b"")]
    docs.SCAN = "other"
    with pytest.raises(ValueError, match="scan"):
        core.file_searchable_output(b"pdf", docs, list)
