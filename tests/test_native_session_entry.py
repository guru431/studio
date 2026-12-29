"""Сверка порядка входных проверок и сохранения второго фактора."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_reject_csrf_before_mail_or_session_data():
    for module in reference, core:
        request = SimpleNamespace(method="POST", headers={}, state=SimpleNamespace())
        live = SimpleNamespace(id=1), "csrf", True, False
        result = module.session_admit(request, live, ("cookie", "csrf", (), ()),
                                      (lambda a, b: a == b, pytest.fail, pytest.fail, pytest.fail),
                                      lambda data, status_code: (data["detail"]["code"], status_code))
        assert result[:2] == (403, ("csrf", 403)) and not vars(request.state)


def test_passkey_attempt_is_reserved_before_verification():
    for module in reference, core:
        events = []
        accounts = SimpleNamespace(reserve_code_attempt=events.append, delete_token=events.append)
        row = dict(digest="digest", user_id=1)

        def verify(*args):
            events.append("verify")

        assert not module.authenticator_passkey(None, {"credential": "[]"}, "token", row, accounts, verify)
        assert not events
        assert module.authenticator_passkey(None, {"credential": "{}"}, "token", row, accounts, verify)
        assert events == ["digest", "verify", "token"]


def test_empty_password_is_free_and_locked_bucket_skips_reservation():
    hooks = lambda _: True, pytest.fail, pytest.fail, pytest.fail
    for module in reference, core:
        assert module.session_password_start(None, 1, "", "key", 5, "dummy", hooks) == (422, None)
        assert module.session_password_start(None, 1, "password", "key", 5, "dummy", hooks) == (429, None)


def test_session_gate_never_publishes_user_before_email_and_lock_checks():
    def run(module, confirmed, locked, path):
        state = SimpleNamespace()
        request = SimpleNamespace(method="GET", headers={}, cookies={"sid": "sample"},
                                  url=SimpleNamespace(path=path), state=state)
        user = SimpleNamespace(id=1)
        live = user, "csrf", True, True
        settings = "sid", "csrf", {"/email"}, {"/lock"}
        checks = pytest.fail, str.upper, lambda _: confirmed, lambda *args: locked
        status, response, _, digest, renewed = module.session_admit(request, live, settings, checks, dict)
        if status == 200:
            assert state.user is user and state.csrf == "csrf" and state.digest == "SAMPLE" and state.locked
        else:
            assert not vars(state) and response["headers"]["Cache-Control"] == "no-store"
        return status, response, digest, renewed

    for confirmed, locked, path, status in (
        (False, True, "/me", 428), (True, True, "/me", 423),
        (True, False, "/me", 200), (False, True, "/lock", 200),
    ):
        args = confirmed, locked, path
        result = run(core, *args)
        assert result == run(reference, *args) and result[0] == status


def test_registration_requires_challenge_and_verification():
    for module in reference, core:
        with pytest.raises(ValueError):
            module.passkey_verify_registration({}, None, "example.test", "https://example.test", pytest.fail)
        request = module.passkey_verify_registration({}, b"example", "example.test", "https://example.test", dict)
        assert request == dict(credential={}, expected_challenge=b"example", expected_rp_id="example.test",
                               expected_origin="https://example.test", require_user_verification=True)
