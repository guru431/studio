from urllib.parse import urlsplit

import pytest

from studio_native import core


def test_settings_and_origins_preserve_the_allowed_shapes(golden):
    for value in ("a"*40, "abc", "A"*40, "0"*39 + "\n"):
        golden(core.studio_revision, value)
    assert core.studio_instance("https://ExAmple.Org///") == '50d7a905e3046b88'
    golden(core.service_origins, "https://example.org//", "  https://example.org/api/  ")
    for value in ("https://example.org", "https://[::1]:8000", "http://example.org", "https://a@example.org",
                  "https://example.org/?q=a", "https://example.org/login/studio/callback"):
        golden(core.oidc_endpoint, value, "")
        golden(core.oidc_endpoint, value, "/login/studio/callback")
        golden(core.service_proxy, urlsplit(value))
    for mode in ("direct", "proxy", "fallback"):
        golden(core.lookup_route, mode)
    with pytest.raises(ValueError):
        core.lookup_route("other")
    for secret in ("", "a"*42, "a"*43, "_"*128, "a"*128+"\n"):
        golden(core.oidc_settings, secret, 8192)


def test_one_time_code_normalization_and_labels(golden):
    for value in ("123 456", "0-12345", "１２３４５６", "12345١", "abcde-FGHIJ", "\x1c123456\t", "abc"):
        golden(core.authenticator_input, value, 6, "abcdefghij")
    for label, account, issuer in (("Код +test", "example.org", "Studio"), ("x", "", "My Studio")):
        uri = core.authenticator_uri("ABCDEF==", label, account, issuer, 6, 30)
        path, separator, query = uri.partition("?")
        assert separator and query
        golden.check("authenticator_uri", (path, [tuple(param.split("=", 1)) for param in query.split("&")]))
    assert core.backup_labels(["abcde12345", "fghij67890"]) == ['abcde-12345', 'fghij-67890']


def test_preview_is_bound_to_session_and_closed_on_expiration_or_protection(golden):
    for value in ("a", "🌿", "ЯЯ", "\ud800"):
        golden(core.preview_size, value, 3)
    for row, now in ((None, 5.), ({"protected_used": True}, 5.), ({"protected_used": False}, 6.)):
        views = {1: ("x", "old", "chat", "body", 1.)}
        core.preview_hold(views, 2, "token", "session", "chat", b"body", (1., 5))
        assert 1 not in views
        assert core.preview_owner(views, 2, "token", "other") is None
        kept = core.preview_owner(views, 2, "token", "session")
        assert core.preview_check(views, 2, kept, {"protected_used": False}, 5.)
        assert not core.preview_check(views, 2, kept, row, now)
        assert views == {}
