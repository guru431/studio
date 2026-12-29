"""Маршрут выдачи и сокрытие системной части журнала Cleaner."""
from types import SimpleNamespace

import pytest

from studio_native import core


def test_cleaner_delivery_checks_address_before_access():
    with pytest.raises(PermissionError):
        core.cleaner_studio_token(None, "other", "expected", pytest.fail, pytest.fail, PermissionError)
    assert not core.cleaner_web_access(True, None)
    assert core.cleaner_web_access(True, SimpleNamespace(routed=True))


def test_journal_shares_redact_profile_for_non_admin():
    settings = lambda: {"base_url": "https://example.test", "key": "sample"}
    for admin in False, True:
        result = core.cleaner_journal_target("abc/def/shared", "shared", admin, settings,
                                              "/{chat}/{request}", "key", pytest.fail)
        assert result == ("https://example.test", "https://example.test/abc/def", {"key": "sample"}, not admin)
    assert core.cleaner_journal_target("bad", "shared", False, pytest.fail, "", "", pytest.fail) is None
