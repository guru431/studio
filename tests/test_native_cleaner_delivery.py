"""Маршрут выдачи и сокрытие системной части журнала Cleaner."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_cleaner_delivery_checks_address_before_access():
    for module in reference, core:
        with pytest.raises(PermissionError):
            module.cleaner_studio_token(None, "other", "expected", pytest.fail, pytest.fail, PermissionError)
        assert not module.cleaner_web_access(True, None)
        assert module.cleaner_web_access(True, SimpleNamespace(routed=True))


def test_journal_shares_redact_profile_for_non_admin():
    for module in reference, core:
        settings = lambda: {"base_url": "https://example.test", "key": "sample"}
        for admin in False, True:
            result = module.cleaner_journal_target("abc/def/shared", "shared", admin, settings,
                                                  "/{chat}/{request}", "key", pytest.fail)
            assert result == ("https://example.test", "https://example.test/abc/def", {"key": "sample"}, not admin)
        assert module.cleaner_journal_target("bad", "shared", False, pytest.fail, "", "", pytest.fail) is None
