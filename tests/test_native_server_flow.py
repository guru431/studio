import asyncio
from types import SimpleNamespace

import pytest

from studio_native import core


def test_replaced_channel_accepts_pending_reply_but_no_new_events():
    async def run(api):
        future = asyncio.get_running_loop().create_future()
        link = SimpleNamespace(hello={"studio_install": "ready"}, agent_id=7, pending={"abc": future}, studio_checks=3)
        active = {7: object()}
        assert api.dispatch_frame(link, {"t": "ev"}, active) is None
        check = {"t": "studio_check", "id": "p"}
        assert api.dispatch_frame(link, check, active) is None and link.studio_checks == 3
        message = {"text": '{"t":"res","id":"abc","data":"я"}'}
        reply = api.incoming_frame(message, link.pending, 100, 8, 100)
        assert api.dispatch_frame(link, reply, active) is None
        assert api.incoming_frame(message, link.pending, 100, 8, 100) is None
        active[7] = link
        assert api.dispatch_frame(link, check, active) == "studio_check"
        with pytest.raises(ValueError, match="studio_check"):
            api.dispatch_frame(link, check, active)
        failed = link.pending["b"] = asyncio.get_running_loop().create_future()
        api.stop_pending(link.pending, ConnectionError)
        assert not link.pending and isinstance(failed.exception(), ConnectionError)
        return future.result(), link.studio_checks

    assert asyncio.run(run(core)) == ({'t': 'res', 'id': 'abc', 'data': 'я'}, 4)


def test_overflow_unsubscribes_one_watcher_only():
    watchers, key = {}, (1, "chat")
    slow, fast = asyncio.Queue(), asyncio.Queue()
    for q in slow, fast:
        core.watch_queue(watchers, key, q, True)
    assert core.queue_event(watchers, key, slow, {"n": 1}, 1)
    assert not core.queue_event(watchers, key, slow, {"n": 2}, 1)
    assert watchers[key] == {fast}
    assert slow.get_nowait() == ("ev", {"n": 1}) and slow.get_nowait() == ("offline", None)
    core.watch_queue(watchers, key, fast, False)
    assert not watchers


def test_reminders_after_view_and_revocation(golden):
    def run(api):
        key = 2, "p", "c"
        card = {"project": "p", "sent": {}, "at": 1, "seen": 0}
        cards = {key: card}
        settings = (lambda uid: {"a": 5, "b": 10, "c": 1}, lambda uid, kind: {"c"})
        results = [api.reminder_targets(cards, key, card, uid, lambda *_: seen, settings, now, 1)
                   for uid, seen, now in [(3, True, 10), (3, False, 14), (3, False, 15), (3, False, 20), (None, False, 30)]]
        assert not cards and results[2][2] == {"b", "c"} and results[3][2] == {"a", "c"}
        return results, card

    golden.check("run", run(core))


def test_mail_window_and_login_source(golden):
    for now in (99, 100, 3699, 3700):
        golden(core.mail_limit, now, 100, "key", 2, 60, 5)
    row = dict(expires=100, attempts=2, ldap_guid=None, email="a", current_email="a", password_stamp=1, pw_hash="pw")
    for kind in ("login", "bridge", "reset", "totp"):
        for fields in ({}, {"current_email": "b"}, {"ldap_guid": "x"}, {"expires": 99}, {"attempts": 3},
                       {"password_stamp": 2}):
            golden(core.mail_token_valid, row | fields, kind, lambda: 99, 3, lambda pw: 1)
    golden(core.login_notice_query, 7, None, "browser", "ip", 10)
    noisy = {"login_fail", "totp_fail"}
    for kind in ("login", "login_fail"):
        detail, _ = golden(core.event_match, 1, kind, "😀я!", None, "ip", 50, (2, 30), noisy)
        assert detail == "😀я"
        for previous in (None, {"id": 8}):
            golden(core.event_writes, 1, kind, (detail, None, None, "ip"), 50, previous, noisy, (5, 200, 30))


def test_connection_edits_preserve_trusted_fields_and_original_mapping(golden):
    options = {"chat": {"a": {"local": True}}}
    conn = SimpleNamespace(id=1, owner_id=3, proxied=True, kind="openai", base_url="u",
                           via_cleaner=False, s06=False, cleaner=False, local_models=False, model_options=options)
    row = dict(user_id=3, kind="openai", base_url="u", via_cleaner=0, s06=0, cleaner=0)
    for patch in ({}, {"s06": 1}, {"user_id": None}, {"base_url": "x"}, {"via_cleaner": 1}):
        golden(core.connection_key_change, conn, row | patch, str)
    golden(core.adopt_links, 3, "chat", [conn], [dict(connection_id=1, models="[]", created=0)], {"openai": ["chat"]})
    golden(core.legacy_links, [(4, None), (1, "chat"), (1, "photo"), (1, "chat")], ("photo", "chat"))
    for model, fields in [("a", None), ("a", {"local": True, "api_id": "b"}), ("b", {"transcript": True}),
                          ("b", {"route": "/bad"})]:
        with pytest.raises(ValueError) as caught:
            core.edit_model(conn, "chat", model, fields, 1, False, bool)
        golden.check("error_args", caught.value.args)
    assert core.edit_model(conn, "chat", "a", None, 1, True, bool) == {"chat": {}}
    assert conn.model_options == {"chat": {"a": {"local": True}}}


def test_streaming_export_rechecks_references_and_manifest(golden):
    def run(api):
        protected = {"secret"}
        index = api.ArchiveIndex(1, {"ok": "path"}, lambda uid, mid: mid in protected)
        assert index.get(None) is None and index.get("secret") is None
        assert index.get("absent") is None and index.get("ok") == "path"
        assert index.readable()
        protected.add("ok")
        assert not index.readable()
        index.released()
        assert index.readable()
        protected.clear()
        index.file(dict(id="ok", mime="text/plain", created=5, download_name="test"), 5, "sum")
        index.start("images")
        index.entry(index.page("images", 1, 4), "hash")
        assert index.chats([{"id": "a"}]) == ["a"]
        index.entry(index.chat("a"), "hash")
        result = index.manifest(1, 2, {}, ("chat",))
        assert result["missing"] == ["absent"]
        protected.add("ok")
        assert not index.readable()
        return result

    golden.check("run", run(core))
    golden(core.export_counts, {"photo": ("images", None)}, ["images"], {}, {"photo": ("mcp", "SELECT 1")})


def test_related_scans_and_preview_owners(golden):
    for shared in (None, [], ["scan"]):
        golden(core.scope_scans, 1, "id", shared)
    assert core.scan_origins([("chat", 0), ("upload", 1)]) == {"chat", "ocr", "translate"}
    sources = {"chat": (("chat_media", ("media_id",)),)}
    assets = [(1, "own"), (2, "other")]
    assert core.restricted_assets(assets, set(), None, sources) is None
    _, args = golden(core.restricted_assets, assets, {"chat"}, 1, sources)
    assert args["assets"] == '[[1, "own"]]'


def test_search_write_plan_and_hidden_thumbnails(golden):
    titles = {"photo": ("images", "prompt"), "chat": ("chats", "title")}
    golden(core.search_index_writes, titles, "body")
    golden(core.index_document, "photo", "p", titles, {"photo": ["SELECT 1"]})
    golden(core.search_metadata_queries, [{"section": "photo", "doc": 3}], 8, titles, {"photo": "media_id"})
    rows = [[{"doc": 1, "thumbnail": "p"}, {"doc": 2, "thumbnail": "q"}]]
    result = golden(core.search_metadata, rows, 8, ["chat"], lambda uid, mid: {"chat"} if mid == "p" else set())
    assert result == {1: {"doc": 1}, 2: {"doc": 2, "thumbnail": "q"}}
    assert rows[0][0]["thumbnail"] == "p"


def test_bridge_receipts_preserve_later_requests_and_accepted_turns():
    def task(error, done=True):
        return SimpleNamespace(cancelled=lambda: False, exception=lambda: error, done=lambda: done)

    held = SimpleNamespace(op="turn", task=task(None))
    key, undo = (1, "c"), []
    accepted = RuntimeError()
    accepted.accepted = {"turn": "a"}
    records = {key: held}
    assert core.receipt_retry(records, key, held, accepted) == ("turn", {"turn": "a"})
    core.receipt_finished(records, key, held, task(accepted))
    assert records[key] is held
    core.receipt_finished(records, key, object(), task(ValueError()))
    assert records[key] is held
    held.task = task(ValueError(), False)
    def rollback():
        undo.append(True)

    assert core.receipt_rollback(records, key, None, rollback) is held.task
    assert not undo
    core.receipt_rollback_done(rollback, held.task)
    assert undo == [True]
    core.receipt_finished(records, key, held, held.task)
    assert not records
    core.receipt_rollback(records, key, accepted, rollback)
    assert undo == [True]


def test_bridge_delivery_after_membership_change_and_reconnect(golden):
    request = SimpleNamespace(headers={"x-studio-window": "a"*32})
    args = {"chat": "a"}
    seen = []
    assert core.agent_request_args(args, request, 1, lambda *_: "codex", lambda *pair: seen.append(pair), "bad") is None
    assert args == {"chat": "a", "window": "a"*32, "engine": "codex"} and seen == [(1, "codex")]
    link = SimpleNamespace(hello={"studio": True}, agent_id=1, metadata_reads=3)
    assert core.agent_request_start(link, args, (True, True), 2, 1, lambda *_: True)
    assert args["include_studio"] and link.metadata_reads == 4
    assert not core.agent_request_start(link, args, (False, True), 2, 1, None)
    data = {"items": [{"pid": "a"}, {"pid": "b"}]}
    assert core.agent_request_result(data, "projects", False, ["a", "b"], (2, 1, 1),
                None, lambda *_: ["b"]) == {"items": [{"pid": "b"}]}
    item = dict(project="p", chat="c", status="done", ago=70)
    event = golden(core.recovered_event, link, item, {}, ({"permission": ""}, {"done": ""}), None, lambda: 100, 50)
    assert event[2] == 50 and event[3]["e"] == {"status": "done"}
    overdue = dict(item, ago=10**400)
    assert golden(core.recovered_event, link, overdue, {}, ({}, {"done": ""}), None, lambda: 100, 50)[2] == 50
    assert not golden(core.agent_session_valid, dict(disabled=0, expires=10), 10, True, None, "digest")
