"""Допуски текущего диалога, инструмента, подключения и копии MCP."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _files(api):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE chats(id,user_id,deleted,connection_id,mcp_tools_off,protected_used);
            CREATE TABLE attachments(user_id, media_id, cleaner_used);
            CREATE TABLE messages(id, chat_id, tools);
            CREATE TABLE media(user_id,id);
            INSERT INTO chats VALUES ('c',1,NULL,2,'{}',0);
            INSERT INTO attachments VALUES (1,'pic',0);
            INSERT INTO media VALUES (1,'pic');
        """)
        tools = [{"tool": "generate", "sid": 3, "stamp": "first", "files": [{"local_media": "pic", "mime": "image/png"}]}]
        db.execute("INSERT INTO messages VALUES ('m','c',?)", (api.json_encode(tools),))
        task = SimpleNamespace(user_id=1, chat_id="c", conn=None)
        item = {"id": 3, "enabled": True, "secret_enc": "first", "protected": False}
        consent = {"3": "first"}
        policy = SimpleNamespace(media_is_protected=lambda *_: False, mcp_model_trusted=lambda *_: False)
        cleaner = SimpleNamespace(dialog_routed=lambda *_: False, attachment_routed=lambda _: False)
        sources = SimpleNamespace(dialog_servers=lambda *_: [3], tool_state=lambda _: ({}, {}), stamp=str)
        allowed = lambda *_: True
        checks = cleaner, policy, sources, lambda _: consent, allowed, lambda *_: None
        file = {"key": "attachment_id", "id": "id", "media_id": "pic"}
        args = db, task, 3, "first", item, (({"name": "upload"},), file), checks
        assert api.mcp_file_allowed(*args)
        row = dict(db.execute("SELECT * FROM chats").fetchone())
        upload = sources, lambda *_: item, ValueError, policy.mcp_model_trusted, allowed
        assert api.mcp_upload_servers(1, row, None, "upload", consent, upload) == [item]
        consent["3"] = "denied"
        assert not api.mcp_upload_servers(1, row, None, "upload", consent, upload)
        assert not api.mcp_file_allowed(*args)
        consent["3"] = "first"
        db.execute("UPDATE chats SET protected_used=1")
        assert not api.mcp_file_allowed(*args)
        policy.mcp_model_trusted = lambda *_: True
        assert api.mcp_file_allowed(*args)
        db.execute("UPDATE attachments SET cleaner_used=1")
        assert not api.mcp_file_allowed(*args)
        checks = (lambda uid, current, step: step), (lambda *_: item), str, allowed
        locator = db, 1, row, ("m", 0, 0)
        yield api.mcp_locate_result(*locator, True, {"image/png"}, checks)
        item["protected"] = True
        assert api.mcp_locate_result(*locator, True, {"image/png"}, checks) is None
        yield api.mcp_locate_result(*locator, False, {"image/png"}, checks)
        item["secret_enc"] = "second"
        assert api.mcp_locate_result(*locator, False, {"image/png"}, checks) is None


def test_result_delivery_and_upload_recheck_every_permission():
    values = list(_files(core))
    assert values == list(_files(reference))
    assert [r[0] for r in values] == ["preview", "inline"]
