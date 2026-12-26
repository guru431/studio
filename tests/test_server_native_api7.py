"""Сверка серверного ядра с эталоном. Проверяем и изменения входного состояния."""
from copy import deepcopy
from itertools import product
import ntpath
import posixpath
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    def run(engine):
        values = deepcopy(args)
        try:
            return getattr(engine, name)(*values), values
        except (ValueError, PermissionError, OverflowError) as error:
            return (type(error), error.args), values

    expected, actual = run(reference), run(core)
    assert expected == actual, name
    return actual


def test_binary_strict_padding_and_slices():
    for length in (*range(18), 65535, 65536, 65537, 1 << 20):
        data = (bytes(range(256)) * (length // 256 + 1))[:length]
        encoded = same("base64_text", data)[0]
        assert same("base64_data", encoded)[0] == data
        assert same("base64_data", encoded.encode())[0] == data
    for value in ("!", "=", "a", "AAA", "AAA=A", "AA===", "AAAA=", "a\nb=", "Ж", "ЖЖЖЖ", "AA=A", "Zh==", "Zm9="):
        same("base64_data", value)


def test_cli_request_parts_discards_and_quota():
    rid, turn = "b" * 32, "1" * 32
    frame = {"id": rid, "turn": turn, "body": "YQ==", "path": "/v1/messages", "more": True}
    limits = 4, 3, 2, 1
    request = SimpleNamespace(turn=turn, purpose=None, parts=1, complete=False)
    for diff in ({}, {"id": 0}, {"id": "z"*32}, {"body": "x"*5}, {"turn": 1}, {"body": "я"},
                 {"beta": "ю"*2049}, {"path": 0}, {"cancel": True}, {"purpose": "vision"}, {"more": 1}):
        for pending in ({}, {"other": request}, {rid: request}):
            same("cli_part", frame | diff, pending, {}, 4, limits)
    for count, complete, same_turn in product((1, 3), (True, False), (True, False)):
        request.parts, request.complete, request.turn = count, complete, turn if same_turn else rid
        same("cli_part", frame, {rid: request}, {}, 4, limits)
        same("cli_part", frame | {"more": not complete}, {}, {rid: (request.turn, count)}, 4, limits)
    result, values = same("cli_part", frame, {}, {}, 3, limits)
    assert result[1] == "busy" and values[2] == {rid: (turn, 1)}
    assert same("cli_part", frame | {"more": False}, {}, values[2], 4, limits)[1][2] == {}
    assert same("cli_part", frame, {}, {"a": (turn, 1), "b": (turn, 1)}, 3, limits)[0][1] == "overflow"


def test_cli_route_and_model_recheck():
    paths = ("/v1/messages", "/v1/messages/count_tokens")
    first = {"path": paths[0], "turn": "a"*32}
    for diff in ({}, {"path": "/"}, {"beta": "v1.0, beta-2"}, {"beta": "xx\n"}, {"turn": "A"*32}):
        same("cli_route", first | diff, paths)
    cfg = SimpleNamespace(model="main", output=80, aliases={"a": "alias"}, api_url="https://example.test")
    for path, model, purpose in product(paths, ("main", "alias", "other", None, []), (None, "vision")):
        for tokens in (True, -1, 128, 10**100):
            same("cli_request", dict(model=model, max_tokens=tokens), path, "v1", purpose, cfg, cfg)
    changed = SimpleNamespace(**(vars(cfg) | {"api_url": "https://new.example.test"}))
    assert same("cli_request", {"model": "main"}, paths[0], "", "agent", cfg, changed)[0][0] is PermissionError


def test_tabs_visibility_pins_and_receipts():
    place = dict(panel_id=2, agent_id=1, project="p", view="chat",
                 pinned_projects='[{"aid":2,"pid":"x"},{"aid":1,"pid":"p"}]')
    rows = [dict(agent_id=1, project="p", active="a", tabs='["a"]'),
            dict(agent_id=2, project="x", active="b", tabs='invalid')]
    visible = same("workspace_doc", place, rows, lambda aid, pid=None: aid == 1)[0]
    assert visible["panel"] is None and len(visible["pins"]) == len(visible["projects"]) == 1
    same("workspace_pins", visible["pins"] * 2, 1, "p", True, 1)
    for chat in "abcd":
        same("tab_open", list("abc"), chat, 3)
        same("tab_move", list("abc"), chat, 18)
        for active in (None, "b", chat):
            same("tab_close", list("abc"), chat, active)
            same("tab_close", [chat], chat, active)
    finished = SimpleNamespace(done=lambda: True)
    active = SimpleNamespace(done=lambda: False)
    rows = {i: SimpleNamespace(at=t, task=task) for i, (t, task) in enumerate(
        [(0, active), (10, finished), (9, finished), (0, finished), (12, finished)])}
    assert list(same("expire_receipts", rows, 20, 10, 2)[1][0]) == [0, 4]


def test_bridge_runtime_denials_and_turn_fields():
    phone = dict(platform="android", android_v1=True, studio=True, agent_version="1", has_pin=True,
                 pin_timeout=True, passive_requests=True, claude_installed=False, models=[], efforts=[], projects_root="")
    for diff in ({}, {"codex": {"models": []}}, {"other": True}, {"desktop_touch": True}, {"has_pin": False},
                 {"claude_installed": 0}, {"desktop": True, "desktop_touch": True}, {"platform": "linux"}):
        same("bridge_runtime", {"studio_runtime": "android"}, phone | diff, ("other",))
    for value in (None, {}, {"a": "я"}, {"a": ["🙂", "π"]}, {"b": ["x"]*101}, {"b": "abc"}, {"aaa": ""}):
        same("turn_answers", value, 1, 2)
    for i, n in product(range(4), repeat=2):
        same("attachment_error", {"images": 1, "attachments": 3}, i, n)


def test_reminders_cards_and_watched_windows():
    queues = [SimpleNamespace(window=window, project=pid, user_id=uid)
              for window, pid, uid in (("x", "p", 1), ("b", "p", 1), ("y", "q", 2), (None, None, 3))]
    for user in (None, 1, 2, 3, 4):
        same("watching_chat", queues, user, "p")
    assert same("chat_windows", queues, "p", 1)[0] == ["b"]
    for known, held in product((False, True), (None, {"request_id": "id", "check": 0}, {"request_id": None})):
        row = dict(status="question", request_id="q", project="p", chat="c", known=known)
        same("completion_notice", row, held, True)
        same("completion_notice", row | {"status": "done"}, held, False)
    card = dict(at=0, seen=5, sent={"a": (1, 6), "b": (2, 0)})
    assert same("reminder_due", card, dict(a=4, b=1, c=0, d=3, e=5), {"d"}, 10, 2)[0] == {"a", "e"}


def test_folder_archive_order_collision_and_errors():
    for engine in (reference, core):
        plan = engine.FolderArchive(["p/dir", "p/z", "p/z"], ["p/dir"], 20, 5)
        assert plan.pop() == ("p/dir", "dir", True)
        for bad, kind in (({"name": "../f", "dir": False}, "bridge"), ({"name": "a", "dir": 1}, "bridge"),
                          ({"name": "..", "dir": False}, "path"), ({"name": "a"*20, "dir": False}, "path")):
            with pytest.raises(ValueError, match=kind):
                plan.expand("p/dir", "dir", {"items": [bad]})
        plan.expand("p/dir", "dir", {"items": [{"name": s, "dir": False} for s in ("a:b ", "A_B", ".q")]})
        assert [plan.pop()[1] for _ in range(4)] == ["dir/a_b", "dir/A_B-2", "dir/_q", "z"]
        assert plan.pop() is None
        with pytest.raises(OverflowError):
            plan.expand("p/dir", "dir", {"items": [{}]})
        with pytest.raises(ValueError, match="path"):
            engine.FolderArchive(["a/b", "b"], [], 20, 5)


def test_folder_search_and_git_limits():
    rows = [{"path": p, "line": line, "text": "🙂"*402} for p in ("p/a", "p/../a", "x/y", "p/") for line in (True, 1, 0)]
    result = same("path_search", {"items": [0, *rows], "complete": 1}, "p", 10)[0]
    assert len(result["items"]) == 1 and len(result["items"][0]["text"]) == 400
    same("path_suggestions", {"items": [None, "abc", "xyz12", "я"], "more": True}, 3)
    for text in ("", "я", "\ud800", "🙂", None):
        data = {"before": text, "after": "x", "exists": True}
        same("bridge_strings", data, ("before", "after"))
        same("git_comparison", data, 3)


def test_mirror_selection_exclusions_and_peer_order():
    for repos in ([], ["0"*64], ["0"*64]*17, [None], ["A"*64], "x"):
        same("copy_repositories", repos)
    for path in (ntpath, posixpath):
        args = ("Straße", path, {1: {"dir": "/STRASSE"}, 2: {"dir": "a\\x"}, 3: {"dir": 0}}, {2})
        assert core.copy_choices(*args) == reference.copy_choices(*args)
    same("copy_matches", [{"project": "p"}], [None, {"pid": "p", "match": "repository"}])
    for paths, patterns in product((["///", "a", "/a/"], [".Git/x"], ["../a"]), (None, [], ["**/a"], ["**/"], [":"])):
        same("mirror_exclusions", paths, patterns, 32)
    rows = [dict(id=i, agent=i, computer="c", project="p", grp=i % 2, auto=0, review_after_turn=1)
            for i in (3, 2, 1)]
    places = {i: {"name": None, "folder": None, "unknown": True} for i in (1, 2, 3)}
    states = {i: ("missing", True) for i in places}
    same("mirror_peer", rows[0], True, places[3], 12, None)
    result = same("mirror_overview", rows, places, states, {1}, {(1, 3): 12}, {(3, 1): "busy"})[0]["items"]
    assert result[0]["peers"][0]["job"] == "busy"
    assert result[1]["peers"] == [] and result[2]["peers"][0]["synced"] == 12
