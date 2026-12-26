"""Контракт между HTTP-обработчиками и ядром при загрузке приложения."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    assert getattr(core, name)(*args) == expected
    return expected


def test_snapshot_digest_etag_head_and_conditional_get():
    entries = [("a/тест.css", b"body"), ("image.png", bytes(range(256))), ("empty", b"")]
    assert len(same("static_version", entries)) == 12
    same("import_hash", '{"imports":{"x":"test"}}')
    value = same("static_entry", b"body", None)
    assets = {entries[0][0]: value}
    path = "a\\тест.css"
    for method in ("GET", "HEAD"):
        for fields in ([], [(b"if-none-match", value[2].encode())],
                       [(b"if-none-match", value[2].encode()), (b"if-none-match", b"other")]):
            same("static_reply", assets, path, dict(method=method, headers=fields))
    for module in (core, reference):
        with pytest.raises(ValueError, match="404"):
            module.static_reply(assets, "none", {"method": "GET"})
        with pytest.raises(ValueError, match="405"):
            module.static_reply(assets, path, {"method": "POST"})
    for status in (200, 304, 404):
        for url in ("/static/v/v1/css", "/static/css"):
            same("static_cache", url, False, status, "v1", "immutable")


def test_page_tokens_escaping_and_offline_paths():
    template = ('{{v}}<link href="/static/a.css"><script src="/static/b.js"></script>'
                '<link href="/static/v/v0/x.css">{{error}} {{imports}} {{preloads}} {{login}}')
    value = '<a title="Привет">&\''
    for offline in (True, False):
        page = same("render_page", template, offline, "v1", value, "{}", "[]")
        assert ("/static/v/v1/a.css" in page) != offline
        assert "/static/v/v0/x.css" in page and value not in page
        assert value not in same("page_field", page, "{{login}}", value)


def test_return_path_origin_and_header_precedence():
    for value in ("sso", "#/code", "#/chat/1?x=y", "#/chat/1/2/3/4", "#/chat/1/2/3/4/5", "//example.test",
                  "#/chat//", "#/chat/..", "#/chat/%20", "#/abc", "#/chat/" + "a"*65, "#/chat?\n",
                  "#/chat?" + "x"*256, "#/chat?" + "x"*257, "#/chat/кириллица", "#/chat?x=3&test=4.5"):
        same("login_target", value, ("chat", "code"), 512, "sso", "/oidc/resume")
    for value in ("", "desktop", "android", "MOBİ", None, "Tablet iPad"):
        same("device_class", value)
    for headers in ([], ["untrusted, 192.0.2.1 "], ["old", "new, "], ["old", "new"]):
        same("forwarded_ip", headers, "fallback")
    for host in ("example.test", "ALTERNATE.TEST:8443", "other.test", ""):
        same("request_origin", "https://example.test/", "https://alternate.test:8443", "", host)


def test_validation_never_echoes_input_and_preserves_email_priority():
    private = {"input": "do not return"}
    long = {"type": "too_long", "loc": ("body", "attachment_ids")}
    bad = {"ctx": {"error": ValueError()}}
    for errors in ([private], [private, long], [long, bad]):
        result = same("invalid_request", errors, ValueError, "email", "long")
        assert "do not return" not in repr(result)
    assert result["detail"]["code"] == "email"
