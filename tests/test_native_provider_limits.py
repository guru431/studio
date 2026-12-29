"""Выбор адреса и выдача токена только действующему подключению."""
from contextlib import closing
import sqlite3

import upstream
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_deleted_provider_is_refused_before_decryption():
    cleaner = SimpleNamespace(routes=pytest.fail, forced=pytest.fail, is_external=pytest.fail)
    for module in reference, core:
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE connections(id, user_id, kind, base_url, token_enc, cleaner, s06, via_cleaner)")
            with pytest.raises(upstream.ConnectionChanged) as err:
                module.provider_secret_for_request(db, SimpleNamespace(id=1), pytest.fail, True, cleaner,
                                                   (pytest.fail, ValueError), upstream)
            assert err.value.deleted and not err.value.route


def test_resource_rejection_differs_from_general_refusal():
    for module in reference, core:
        choices = "busy", "offline", "refused"
        for code in (401, 403, 404):
            assert module.owui_response_status(code, None, choices) is None
            assert module.owui_response_status(code, "missing", choices) == (404, "missing")
        assert module.owui_response_status(413, "missing", choices) == (422, "refused")
        assert module.owui_response_status(503, None, choices) == (503, "offline")
