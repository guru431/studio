"""Выбор сессии, области блокировки, режима входа и каталога."""
from fastapi import HTTPException
from types import SimpleNamespace

import pytest

from studio_native import core


def test_restricted_media_checks_only_current_viewer():
    assert not core.session_media_locked(2, "f", {"chat"}, 1, pytest.fail)
    assert not core.session_media_locked(2, "f", set(), 2, pytest.fail)
    assert core.session_media_locked(2, "f", {"chat"}, 2, lambda *_: {"ocr", "chat"})


def test_login_continuation_does_not_renew_session():
    request = SimpleNamespace(query_params={"continue": "cleaner"}, cookies={"sid": "sample"})
    oidc = SimpleNamespace(RESUME_PATH="/resume", HEADERS={"Cache-Control": "no-store"}, pending=lambda _: ())

    def user(value, *, renew):
        assert value == "sample" and not renew
        return True

    reply = core.session_login_page(request, "sid", oidc, user, lambda path, **kw: (path, kw), pytest.fail)
    assert reply == ("/resume", {"status_code": 303, "headers": oidc.HEADERS})


def test_unreadable_directory_and_authenticator_do_not_downgrade():
    with pytest.raises(RuntimeError):
        core.directory_settings_active(({"enabled": True}, True), pytest.fail, RuntimeError)
    with pytest.raises(HTTPException) as err:
        core.authenticator_available("reenter", HTTPException)
    assert err.value.status_code == 503
    assert core.session_lock_timeout(0) == 0
    with pytest.raises(ValueError):
        core.session_lock_timeout(None)
