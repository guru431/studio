"""Сверка проверки роли, ограничения окна и одноразовой настройки второго фактора."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_revalidate_role_after_upload_and_before_exposing_sections():
    for module in reference, core:
        seen = []
        request = SimpleNamespace(scope={"method": "POST"}, cookies={}, url=SimpleNamespace(path="/api/admin"),
                                  state=SimpleNamespace(digest="session", admin_required=True))
        policy = SimpleNamespace(blocks=lambda *a: False, hidden=lambda _: {"chat"},
                                 RESTRICTED=SimpleNamespace(set=seen.append))
        fresh = SimpleNamespace(id=3, is_admin=False)

        def live(key, *, renew):
            assert not renew
            return fresh, "", False, True

        def admin(req):
            assert req.state.user is fresh
            raise PermissionError

        with pytest.raises(PermissionError):
            module.session_revalidate(request, "key", set(), live, policy, admin)
        assert not seen
        policy.blocks = lambda *a: True
        assert module.session_revalidate(request, "key", set(), live, policy, admin) == 423
        assert not seen


def test_setup_ticket_bound_to_session_and_half_open_interval():
    for module in reference, core:
        def open_ticket(session, now):
            return module.authenticator_ticket("ticket", session, 12, lambda: now,
                                               lambda _: '["totp-setup","a","A",10]', str.lower)
        assert open_ticket("a", 10) == ("A", "a")
        for session, now in (("a", 9), ("b", 11), ("a", 22)):
            with pytest.raises(ValueError):
                open_ticket(session, now)
