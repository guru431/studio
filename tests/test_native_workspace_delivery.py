"""Права, снимки и изменение состояния между приёмом просьбы и выдачей ответа."""
import asyncio
from contextlib import closing
from io import BytesIO
import json
from types import SimpleNamespace

import pytest

import db
from studio_native import core


@pytest.fixture
def database(schema_db):
    with closing(db.connect(":memory:")) as conn:
        conn.deserialize(schema_db)
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(7,'owner','Owner','hash',0)")
        conn.executemany("INSERT INTO agents(id,user_id,name,key_hash,created) VALUES(?,7,?,?,0)",
                         [(5, "a", "old"), (6, "b", "other")])
        yield conn


def test_rotation_respects_channel_and_current_key(database):
    row = {"id": 5, "key_hash": "old"}
    database.execute("BEGIN")
    for links, key, result in [({5: True}, "new", "device_online"), ({}, "other", "changed"),
                               ({}, "new", "rotated"), ({}, "later", "changed")]:
        assert core.bridge_rotate_key(database, 7, row, key, links) == result
    assert database.execute("SELECT key_hash FROM agents WHERE id=5").fetchone()[0] == "new"
    assert core.bridge_revoke_device(database, 8, 5) is None
    database.rollback()
    assert database.execute("SELECT key_hash FROM agents WHERE id=5").fetchone()[0] == "old"


def test_reloading_cli_turn_rechecks_role_key_and_gateway(database):
    database.execute("INSERT INTO studio_cli(id,enabled,settings,token_enc) VALUES(1,1,'{}',x'41')")
    database.execute("INSERT INTO studio_cli_turns VALUES(5,'turn',7,'p','chat',100)")
    link = SimpleNamespace(user_id=7, agent_id=5, key_hash="old", hello={"android_v1": True})
    projects = SimpleNamespace(agent=lambda *_: True, role=lambda *_: None)
    model = SimpleNamespace(model="main", api_url="https://example.test")
    cli = SimpleNamespace(Config=SimpleNamespace(model_validate_json=lambda _: model), available=lambda *_: True,
                          gateway=lambda _: True, vision=lambda: "vision-model")

    def read(stamp=101):
        return core.cli_authorize_request(database, link, "turn", "vision", stamp, cli, projects)

    config, token = read()
    assert config.model == "vision-model" and token == b"A"
    with pytest.raises(PermissionError):
        read(86500)
    projects.role = lambda *_: "viewer"
    with pytest.raises(PermissionError):
        read()
    projects.role = lambda *_: None
    link.key_hash = "changed"
    with pytest.raises(PermissionError):
        read()
    link.key_hash = "old"
    cli.gateway = lambda _: False
    with pytest.raises(PermissionError):
        read()


def test_link_replaced_before_delivery_and_readonly_precedes_capability():
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=7), digest="session"))
    link = object()
    agent = {"platform": "android", "user_id": 7}
    access = SimpleNamespace(owner=lambda *_: agent)
    calls = []

    def refuse(status, code, message):
        return ValueError(code)

    def readonly(*_):
        raise PermissionError

    with pytest.raises(PermissionError):
        core.workspace_project(request, 5, "a" * 16, None, True, "cap",
                                 (access.owner, readonly, lambda *_: calls.append("cap"), refuse))
    with pytest.raises(ValueError, match="offline"):
        core.workspace_delivery(request, 5, "p", False, False, (agent, link, {"engine": "studio"}),
                                  (lambda *_: True, access, lambda *_: calls.append("cli"), refuse, {5: object()}))
    assert not calls


def test_chat_completion_is_scoped_and_late_seen_cannot_hide_newer_answer(database):
    for revision in ["first", "second"]:
        assert core.workspace_completed(database, 5, "p", "chat", None, lambda _: revision, lambda: 10) == revision
    core.agent_mark_read(database, 5, "p", 7, [("chat", "first")])
    assert core.workspace_revision(database, 5, "p", "chat") == "second"
    assert core.workspace_revision(database, 5, "q", "chat") is None
    assert len(core.agent_unread(database, 5, 7, None)) == 1
    core.workspace_clear_attention(database, 5, "chat")
    assert core.workspace_revision(database, 5, "p", "chat") is None


def test_mirror_history_reversed_and_old_fingerprint_preserved(database):
    def seal(value):
        return json.dumps(value).encode() if value is not None else None

    def decode(blob):
        return json.loads(blob) if blob is not None else None

    group = core.mirror_new_group(database, 7)
    codec = decode, seal, 8
    first, second = (core.mirror_insert_copy(database, group, aid, f"p{aid}", (None, None, None), str.casefold, seal)
                     for aid in (5, 6))
    v1, v2 = ["file", "a" * 64, 1, 0], ["file", "b" * 64, 2, 0]
    core.mirror_write_snapshot(database, (first, second), ({"f": v1}, {"f": v1}), 10, False, codec)
    core.mirror_write_snapshot(database, (second, first), ({"f": v2}, {"f": v2}), 20, False, codec)
    assert core.mirror_last_sync(database, first, second) == 20
    blobs = core.mirror_held_blobs(database, second)
    assert core.mirror_decode_versions(blobs, decode) == {"f": {tuple(v1), tuple(v2)}}
    assert [decode(raw) for raw in core.mirror_read_snapshot(database, first, second)[:2]] == [{"f": v2}] * 2
    core.mirror_set_policy(database, group, [], ["*.tmp"], (b"marker", decode, seal, ValueError))
    core.mirror_set_policy(database, group, ["cache"], None, (b"marker", decode, seal, ValueError))
    assert core.mirror_exclusion_policy(database, group, decode) == (["cache"], ["*.tmp"])


def test_personal_ticket_and_chunk_check_detect_changed_server():
    session = SimpleNamespace(uid=7, sid=3, stamp="a")
    row = dict(enabled=True, secret_enc="a")
    request = SimpleNamespace(state=SimpleNamespace(digest="session"))
    path = "документы/заметка.txt"
    url = core.personal_issue_ticket(session, "file", path, str, lambda: 20, str.encode)
    encoded = url.removeprefix("/api/my-files/3/download/")
    checks = bytes.decode, lambda: 35, lambda *_: row, str
    assert core.personal_redeem_ticket(7, 3, encoded, (1000, 15), checks) == (row, "file", path)
    assert core.personal_stream_live(request, session, lambda *_: True, checks[2])
    row["secret_enc"] = "b"
    assert not core.personal_stream_live(request, session, lambda *_: True, checks[2])
    with pytest.raises(ValueError):
        core.personal_redeem_ticket(7, 3, encoded, (1000, 15), checks)


def test_verified_snapshot_cache_closes_only_evicted_or_unverified_data():
    calls = []
    timer = SimpleNamespace(cancel=lambda: calls.append("cancelled"))
    loop = SimpleNamespace(call_later=lambda ttl, drop, key: calls.append((ttl, key)) or timer)
    current, old, discarded = BytesIO(), BytesIO(), BytesIO()
    cache = {"old": (old, 4, timer)}
    core.personal_return_snapshot(cache, "current", current, True, (13, 10), (6, 2, 8), (lambda: loop, None))
    assert old.closed and not current.closed
    assert calls == ["cancelled", (3, "current")]
    assert core.personal_take_snapshot(cache, "current", False) is current
    assert calls[-1] == "cancelled" and not cache
    core.personal_return_snapshot(cache, "discarded", discarded, False, (13, 10), (1, 2, 8), (lambda: loop, None))
    assert discarded.closed and not cache
    current.close()


def test_local_preview_reads_exact_limit_and_detects_longer_file(tmp_path):
    path = tmp_path / "пример.bin"
    with pytest.raises(FileNotFoundError):
        core.personal_preview_file(path, 3)
    path.write_bytes(b"a\x00b")
    assert core.personal_preview_file(path, 3) == b"a\x00b"
    assert core.personal_preview_file(path, 2) is None


def test_search_checks_internet_before_reading_the_fallback_key():
    def forbidden():
        pytest.fail("A key must not be read for a cached page or a disabled tool")

    url = "https://example.test/"
    cached = {"text": "first"}
    page, key = core.web_cache_request(url, forbidden, {url: cached}, 4)
    assert key is None and page == cached and page is not cached
    with pytest.raises(ValueError, match="Интернет выключен"):
        core.web_search_choice({}, None, 100, None, forbidden, lambda: False, ValueError)
    assert core.web_search_choice({}, None, 100, {"text": "a"}, forbidden, None, ValueError) == (0, None)


def test_caption_source_normalizes_newlines_and_decodes_incomplete_utf8(tmp_path):
    path = tmp_path / "source.vtt"
    path.write_bytes(b"WEBVTT\r\n\r\n00:00:00.000 --> 00:00:02.000\rFirst \xf0\x9f")
    meta = {"automatic_captions": {"en-orig": []}}

    def formatter(text, *, vtt):
        assert vtt and "\r" not in text
        return text

    track = core.web_video_subtitles(path, meta, ("id", "url", "en-orig"), True, formatter, (30, 10), ValueError)
    assert track["language"] == "en" and track["automatic"] is True
    assert track["text"].endswith("First �")
    assert track["srt"].startswith("WEBVTT\n\n")


def test_catalogue_result_is_public_while_saved_rows_keep_the_download_key():
    seen = []

    def remember(uid, rows):
        seen.append((uid, rows))
        return "index"

    rows = [{"title": "Title", "authors": ["Author"], "_file": "private", "year": "2000"}]
    answer = core.catalogue_results(7, ["a", "b"], [(rows, 3), ValueError()], 10, remember)
    assert answer["unavailable"] == ["b"] and answer["quota"] == 3 and answer["search_id"] == "index"
    assert "_file" not in answer["results"][0]
    assert seen == [(7, rows)] and seen[0][1][0]["_file"] == "private"


def test_late_rollback_and_recovered_turn_use_the_same_reservation():
    key = 5, "p", "chat"
    records = {}
    member = core.BridgeMemberTurn()
    back = core.bridge_turn_reservation(records, key, member, 2)
    owner = core.BridgeMirrorTurn(object(), "p")
    core.bridge_turn_reservation(records, key, owner, 2)
    owner.accepted("current")
    back()
    assert records[key] is owner
    done = {"project": "p", "chat": "chat", "turn": "past", "e": {"status": "done"}}
    assert core.sync_intent(records, core.BridgeMirrorTurn, 5, done, True) is None
    done["turn"] = "current"
    assert core.sync_intent(records, core.BridgeMirrorTurn, 5, done, True) is owner.request
    assert not records


def test_cancelled_waiter_does_not_cancel_pending_request_or_lose_rollback():
    async def run():
        records, cancelled = {}, []
        key = (7, "receipt")
        future = asyncio.get_running_loop().create_future()
        waiter = core.bridge_receipt_start(records, key, "turn", future, asyncio, lambda: 10)
        assert records[key].task is future and records[key].at == 10
        waiter.cancel()
        core.bridge_receipt_abort(records, key, asyncio.CancelledError(), lambda: cancelled.append(True))
        assert not future.done() and not cancelled
        future.set_exception(ValueError("declined"))
        await asyncio.sleep(0)
        assert not records and cancelled == [True]

    asyncio.run(run())


def test_activity_projects_are_rechecked_after_loading_titles():
    calls = []

    def agent(uid, aid, *, shared):
        calls.append((uid, aid, shared))

    access = SimpleNamespace(agent=agent, projects=lambda *_: ["visible"])
    items = {"a": {"project": "visible"}, "b": {"project": "revoked"}}
    assert core.device_activity_finish(items, 7, 5, True, access) == [items["a"]]
    assert calls == [(7, 5, True)]


def test_turn_limit_is_rechecked_after_channel_replacement():
    link = SimpleNamespace(hello={"limits": {"images": 2, "attachments": 2}})
    bridge = SimpleNamespace(LINKS={5: link}, LIMITS_MAX={"images": 12, "attachments": 12},
                             LEGACY_LIMITS={"images": 1, "attachments": 1})
    raw = b'{"text": "", "images": [1, 2], "attachments": []}'

    def refuse(status, code, message):
        return ValueError(message)

    body, current = core.device_turn_body(raw, 5, bridge, lambda d: SimpleNamespace(**d), 8, "empty", refuse)
    assert current is link
    with pytest.raises(ValueError, match="до 1"):
        core.device_turn_count(SimpleNamespace(hello={}), bridge, body.images, body.attachments, refuse)
