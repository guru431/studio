"""Выбор сессии, области блокировки, режима входа и каталога."""
from fastapi import HTTPException
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_restricted_media_checks_only_current_viewer():
    for module in reference, core:
        assert not module.session_media_locked(2, "f", {"chat"}, 1, pytest.fail)
        assert not module.session_media_locked(2, "f", set(), 2, pytest.fail)
        assert module.session_media_locked(2, "f", {"chat"}, 2, lambda *_: {"ocr", "chat"})


def test_login_continuation_does_not_renew_session():
    request = SimpleNamespace(query_params={"continue": "cleaner"}, cookies={"sid": "sample"})
    oidc = SimpleNamespace(RESUME_PATH="/resume", HEADERS={"Cache-Control": "no-store"}, pending=lambda _: ())

    def user(value, *, renew):
        assert value == "sample" and not renew
        return True

    for module in reference, core:
        reply = module.session_login_page(request, "sid", oidc, user, lambda path, **kw: (path, kw), pytest.fail)
        assert reply == ("/resume", {"status_code": 303, "headers": oidc.HEADERS})


def test_unreadable_directory_and_authenticator_do_not_downgrade():
    for module in reference, core:
        with pytest.raises(RuntimeError):
            module.directory_settings_active(({"enabled": True}, True), pytest.fail, RuntimeError)
        with pytest.raises(HTTPException) as err:
            module.authenticator_available("reenter", HTTPException)
        assert err.value.status_code == 503
        assert module.session_lock_timeout(0) == 0
        with pytest.raises(ValueError):
            module.session_lock_timeout(None)
