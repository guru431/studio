"""Параметры загрузчика и границы повторов."""
from types import SimpleNamespace

from studio_native import core


def test_download_validation_and_private_cookie_scope(golden):
    urls = ["https://youtu.be/watch"] * 2 + ["https://music.youtube.com/"]
    options = dict(playlist_items="", playlist_start=None, playlist_end=None, trim_start=None, trim_end=None,
                   saved_cookies=True, metadata_only=False, cookies=False, translate=False, proxy="direct", proxy_url="")
    urls = core.download_urls(urls)
    assert urls == ['https://youtu.be/watch', 'https://music.youtube.com/']
    assert len(urls) == 2
    assert core.download_options(SimpleNamespace(**options, urls=urls)) is None
    for override in (dict(cookies=True), dict(metadata_only=True), dict(proxy="custom"), dict(proxy_url="invalid"),
                     dict(urls=["https://youtube.com.example.org/"]), dict(playlist_items="2-1")):
        golden(core.download_options, SimpleNamespace(**(options | {"urls": urls} | override)))


def test_service_counts_mask_keys_and_keep_only_job_endpoints(golden):
    settings = dict(asr="https://a.example.org https://b.example.org", asr_key="first", asr_pin="",
                    remote="https://c.example.org/v1", remote_key="second")
    for edit, expected in (({"asr": True, "remote": True}, {"asr": 2}), ({"remote": True}, {"remote": 1}), ({}, {})):
        endpoints, service = golden(core.broker_services, {"edit": edit}, settings)
        assert core.broker_counts(service) == expected
        assert len(endpoints) == sum(expected.values())
        assert not ("remote_key" in service and "asr_key" in service)
    for fallback in (True, False):
        job = {"download": {"proxy": "custom", "fallback_routes": fallback}}
        assert core.broker_route(job, {"route": "direct"}) == ("direct" if fallback else "custom")
        assert core.broker_route(job, {"route": "personal"}) == "custom"


def test_proxy_hosts_are_validated_before_use(golden):
    for value, scheme in (("[::1]:8080", "https"), ("https://пример.рф/resource", None), ("host", "http")):
        golden(core.broker_target, value, scheme)
    for value in ("ftp://a", "http://host:0", "https://a#f", "http://example.org%2fother", "http://u@h"):
        golden(core.broker_target, value, None)
    for url in ("http://example.org", "https://example.org:8080", "socks5h://example.org"):
        golden(core.broker_endpoint, url)
    golden(core.broker_endpoint, "http://example.org:0")


def test_retry_order_and_cancellation():
    attempts = core.DownloadAttempts(dict(saved_cookies=True, fallback_routes=True, proxy="custom"))
    assert attempts.retry(1, "", True, "extractor") == "refresh"
    assert attempts.retry(1, "", True, "") == "cookies"
    assert attempts.retry(1, "", True, "") == "configured"
    assert attempts.retry(1, "", True, "extractor") == "direct"
    assert attempts.retry(1, "", True, "") is None
    attempts = core.DownloadAttempts(dict(fallback_routes=True, proxy="configured"))
    assert attempts.retry(1, "", True, "network") == "direct"
    assert attempts.retry(1, "", True, "") is None
    attempts = core.DownloadAttempts(dict(fallback_routes=True, proxy="direct"))
    assert attempts.retry(1, "cancelled", True, "extractor") is None
    attempts = core.DownloadAttempts(dict(fallback_routes=True, proxy="direct"))
    assert attempts.retry(1, "", False, "extractor") == "refresh"
    assert attempts.retry(1, "", False, "extractor") is None


def test_worker_terminal_decisions(golden):
    assert golden(core.media_admission, [0] * 8, None, 1)
    assert golden(core.media_admission, [0] * 4, [1, 2, 1, 1], 1)
    assert not golden(core.media_admission, [0] * 4, [1, 2, 1, 3], 1)
    assert core.worker_cleanup("running", True, 600, 500, False, False) == "restart"
    assert core.worker_cleanup("running", True, 600, 500, True, False) == "purge"
    assert core.worker_cleanup("uploading", False, 11, 500, False, True) == "cancel"
    assert core.worker_cleanup("uploading", False, 10, 500, False, True) is None
    assert core.worker_disposition("", {"reason": "space"}, True, False, True) == ("cancelled", True)
    assert core.worker_disposition("worker", {"reason": "quota"}, False, True, True) == ("quota", False)
