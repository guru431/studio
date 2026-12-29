"""Выдача ссылки только владельцу и контроль сессии, которую закрывают."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_recover_link_only_for_its_owner_before_expiry():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE chat_shares(id, user_id, token_enc, expires)")
        conn.execute("INSERT INTO chat_shares VALUES ('share', 1, 'sample', 15)")
        request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=1)))
        for module in reference, core:
            request.state.user.id = 1
            url = module.owner_share_address(conn, "share", request, 14, str.upper, lambda r, t: "#" + t)
            assert url == {"url": "#SAMPLE"}
            assert module.owner_share_address(conn, "share", request, 15, pytest.fail, pytest.fail) is None
            request.state.user.id = 2
            assert module.owner_share_address(conn, "share", request, 14, pytest.fail, pytest.fail) is None


def test_cannot_end_current_session():
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=1), digest="current"))
    journal = SimpleNamespace(handle=lambda digest: digest[:4])
    for module in reference, core:
        assert not module.owner_end_session(request, "curr", pytest.fail, None, journal)
