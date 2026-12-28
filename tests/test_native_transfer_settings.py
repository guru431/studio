"""Владение подключением и проверка версии реквизитов перед передачей."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

from studio_native import core, reference


@pytest.fixture(params=[reference, core])
def engine(request):
    return request.param


def test_resaving_unchanged_account_keeps_download_but_change_invalidates_it(engine):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE yandex_disk_connections(id INTEGER PRIMARY KEY, user_id, secret_enc)")
        saved = SimpleNamespace(login="user", model_dump_json=lambda: "v1")
        accounts = [{"id": 8, "login": "User"}]
        assert engine.disk_commit(db, 3, None, saved, accounts, None, None) is None
        first = engine.disk_commit(db, 3, None, saved, [], None, str.encode)
        assert first == {"id": 1, "login": "user", "configured": True}

        def account(uid, ident):
            return db.execute(*engine.disk_connection_query(uid, ident)).fetchone()

        def refused(*args):
            raise ValueError(*args)

        row = account(3, 1)
        token = engine.DiskDownload(100, 3, 1, engine.sha256_hex(row["secret_enc"]), [])
        assert engine.disk_commit(db, 3, row, saved, [first], lambda _: saved, None) == first
        args = {"ticket": token}, "ticket", 3, 105, 10, True, (account, refused, refused)
        assert engine.disk_download_source(*args) == (token, row)
        updated = SimpleNamespace(login="user", model_dump_json=lambda: "v2")
        assert engine.disk_commit(db, 3, row, updated, [first], lambda _: saved, str.encode) == first
        with pytest.raises(ValueError):
            engine.disk_download_source(*args)
        assert account(4, 1) is None


def test_upload_refuses_bad_path_and_non_decimal_or_oversized_content(engine):
    def fail(*args):
        raise ValueError(*args)

    headers = {"x-studio-filename": "music%2Fvoice.wav", "content-length": "512"}
    assert engine.disk_upload_fields(headers, 256, 512, fail) == (("music", "voice.wav"), 512)
    for name, length, code in [("../voice", "0", "yandex_disk_path"), ("voice", "1.5", "yandex_disk_input"),
                               ("voice", "513", "yandex_disk_size")]:
        headers.update({"x-studio-filename": name, "content-length": length})
        with pytest.raises(ValueError) as err:
            engine.disk_upload_fields(headers, 256, 512, fail)
        assert err.value.args[1] == code
