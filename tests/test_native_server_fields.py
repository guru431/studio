from urllib.parse import urlsplit

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args), (name, args)
    return result


def test_settings_and_origins_preserve_the_allowed_shapes():
    for value in ("a"*40, "abc", "A"*40, "0"*39 + "\n"):
        same("studio_revision", value)
    same("studio_instance", "https://ExAmple.Org///")
    same("service_origins", "https://example.org//", "  https://example.org/api/  ")
    for value in ("https://example.org", "https://[::1]:8000", "http://example.org", "https://a@example.org",
                  "https://example.org/?q=a", "https://example.org/login/studio/callback"):
        same("oidc_endpoint", value, "")
        same("oidc_endpoint", value, "/login/studio/callback")
        same("service_proxy", urlsplit(value))
    for mode in ("direct", "proxy", "fallback"):
        same("lookup_route", mode)
    for lib in (core, reference):
        with pytest.raises(ValueError):
            lib.lookup_route("other")
    for secret in ("", "a"*42, "a"*43, "_"*128, "a"*128+"\n"):
        same("oidc_settings", secret, 8192)


def test_one_time_code_normalization_and_labels():
    for value in ("123 456", "0-12345", "１２３４５６", "12345١", "abcde-FGHIJ", "\x1c123456\t", "abc"):
        same("authenticator_input", value, 6, "abcdefghij")
    same("authenticator_uri", "ABCDEF==", "Код +test", "example.org", "Studio", 6, 30)
    same("authenticator_uri", "ABCDEF==", "x", "", "My Studio", 6, 30)
    same("backup_labels", ["abcde12345", "fghij67890"])


def test_preview_is_bound_to_session_and_closed_on_expiration_or_protection():
    for value in ("a", "🌿", "ЯЯ", "\ud800"):
        same("preview_size", value, 3)
    for lib in (core, reference):
        for row, now in ((None, 5.), ({"protected_used": True}, 5.), ({"protected_used": False}, 6.)):
            views = {1: ("x", "old", "chat", "body", 1.)}
            lib.preview_hold(views, 2, "token", "session", "chat", b"body", (1., 5))
            assert 1 not in views
            assert lib.preview_owner(views, 2, "token", "other") is None
            kept = lib.preview_owner(views, 2, "token", "session")
            assert lib.preview_check(views, 2, kept, {"protected_used": False}, 5.)
            assert not lib.preview_check(views, 2, kept, row, now)
            assert views == {}
