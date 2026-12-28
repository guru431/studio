"""Контракты переходов чата, подготовки файлов и одноразовой проверки Cleaner."""
from collections import namedtuple
from copy import deepcopy
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    baseline = deepcopy(args)
    expected = getattr(reference, name)(*baseline)
    actual = getattr(core, name)(*args)
    assert actual == expected and args == baseline, name
    return actual


def invalid(name, *args):
    for api in (reference, core):
        with pytest.raises(ValueError):
            getattr(api, name)(*args)


def test_call_order_identity_and_protected_urls():
    call = SimpleNamespace(name="find", arguments="url")
    other = SimpleNamespace(name="find", arguments="url")
    mcp = SimpleNamespace(calls={"find": (None, "lookup", "server", {})}, confirm_hint=lambda _: {"confirm": {}})
    task = SimpleNamespace(mcp=mcp, gone=[(other, ("old", "search"))], protected=True, part=2, seen=set(),
                           _polls=lambda c: False)
    checks = lambda raw: None, lambda raw: raw == "url"

    def blocked(c):
        return same("turn_call_guard", task, c, "key", "unknown", checks, {}, ("gone", "blocked", "confirm"))

    assert blocked(other)["error"] == "gone"
    assert blocked(call)["error"] == "blocked"
    task.seen.add("key")
    assert blocked(call) == {"kind": "duplicate", "tool": "lookup"}
    task._polls = lambda c: True
    assert blocked(call)["error"] == "blocked"
    call.arguments = "{}"
    assert blocked(call)["error"] == "confirm"
    task.part = None
    assert blocked(call) is None
    same("turn_confirm_view", "server", "tool", {"x": 1}, {"confirm": {"message": "да?"}})
    for kind in ("knowledge", "table", "document", "mcp", "duplicate"):
        step = same("turn_fit_builtin", "find", {"kind": kind, "text": "ab"}, lambda row: row | {"text": "a"})
        same("turn_record_call", step | {"images": ["data"]}, set(), "key")


def test_pause_restores_renamed_and_missing_tools():
    Call = namedtuple("Call", "id name arguments")
    data = {"action": "run", "rounds": 2, "seen": ["a", "b"], "parts": 1, "images": ["pic"],
            "targets": {"a": [1, "tool", "srv", "contract"], "b": [2, "gone", "other"]},
            "call": {"id": "1", "name": "a", "arguments": "{}"},
            "rest": [{"id": "1", "name": "b", "arguments": "[]"}]}
    task = SimpleNamespace(gone=[])
    same("turn_resume_state", task, data)
    calls = same("turn_resume_tools", task, data, {"renamed": (SimpleNamespace(sid=1), "tool", "srv", {})}, Call)
    assert task.confirmed is calls[0] and calls[0].name == "renamed"
    assert task.gone[0][0] is calls[1] and task.confirmed_contract == "contract"
    assert task.round_images == ["pic"] and task.round_images is not data["images"]


def test_part_timing_cuts_and_memory_text():
    task = SimpleNamespace(parts=0, part_round=False, long=False, deadline=10.)
    words = "bad", "one", "max {}"
    same("turn_part_error", None, task, 1, words)
    step, _, _ = same("turn_part_start", task, "отчёт", 60, 10)
    same("turn_parts_extend", task, 60, 10)
    assert task.deadline == 60 and task.parts == 1
    same("turn_part_error", ("title", "job"), task, 1, words)
    task.part_round = False
    same("turn_part_error", ("title", "job"), task, 1, words)
    for text, error in ((" а🙂 ", None), (" ", None), ("", "error")):
        message, result = same("turn_part_result", text, error, 2, "empty", lambda row: row)
        same("turn_part_finish", dict(step), result, message, .0015)
    for value in (None, 42, "a /файл_9.X", "字" * 100, "²🙂;"):
        same("turn_image_name", {"tool": value})
        same("turn_memory_text", {"text": value}, 10)
    for empty in (True, False):
        same("turn_memory_refusal", empty, "пусто", "нет")


def test_skill_permutation_and_bulk_inserts():
    Button = namedtuple("Button", "key name")
    builtin = {"ru": [Button("a", "текст"), Button("b", "ещё")], "en": [Button("a", "text")]}
    for ids in (["b", "a"], ["a", "a"], ["b"], ["z", "a"]):
        same("skill_reorder", 5, ids, [("a",), ("b",)])
    same("skill_bindings", [("a", "x", "desc", "text", "chat", True, False)], ["a"], 5, 1, 4.)
    same("role_bindings", [dict(name="роль", text="текст", id=3)], ["a"], 5, 2, 4.)
    same("builtin_button_sets", builtin, {"a"})


def test_project_file_commands_and_isolated_process():
    item = dict(media_id="file", user_id=1, name="item", size=5)
    children = [dict(item, name=name) for name in ("item", ".x", "__MACOSX", "__pycache__")]
    children += [dict(item, user_id=2), dict(item, media_id=None, name="folder"), dict(item, size=None)]
    assert len(same("project_tool_children", 1, children, "dir/")) == 2
    for name in ("a.txt", "a.ZIP", "b.csv", ".txt"):
        for action in ("pack_archive", "write_file"):
            same("project_command_file", action, {"filename": name, "paths": ["p"], "append_to": "a"}, str.strip)
    files = [("a.TXT", b"word")]
    assert same("project_command_text", files, {"text": "я"}, bytes.decode, 6) == "wordя".encode()
    invalid("project_command_text", files, {"text": "я"}, bytes.decode, 5)
    for ident in (None, "a"*32, "b"*32, "A"*32):
        same("project_document_id", ident, "открой " + "a"*32)
    image = "sha256:" + "a"*64
    for timeout in (10, 600):
        command = same("isolated_python_command", image, "id", timeout, "runner")
        assert "--pull=never" in command and "--network=none" in command
    for timeout in (9, 601, True, 60., 2**100):
        invalid("isolated_python_command", image, "id", timeout, "runner")
    invalid("isolated_python_command", "tag", "id", 30, "runner")
    assert same("isolated_python_env", {"HOME": "user", "OTHER": "private"}) == {"HOME": "user"}


def test_file_conversions_and_previews():
    data = [("A.DJV", b""), ("a.xlsm", b""), ("a.fbz", b"")]
    for action in ("extract", "compare", "merge", "convert", "unknown"):
        same("file_preparations", action, data, {"target": "pdf"}, set(), {".xlsx": ".csv"}, PurePosixPath)
    same("file_conversion_target", "searchable", {}, {".pdfa-both"})
    same("file_conversion_target", "convert", {"target": "xlsx"}, set())
    invalid("file_conversion_target", "convert", {"target": "images.pdf"}, set())
    same("file_table_preview", [["a"]] + [[i] for i in range(15)])


def test_cleaner_preview_expiry_replacement_and_replay():
    conn = SimpleNamespace(id=1, user_id=7)
    preview = SimpleNamespace(conn=conn, user_id=7, item_id="x", expires=9., model="m", messages=["x"], snapshot="a")
    tickets = {"expired": SimpleNamespace(expires=2., user_id=8, item_id="y"), "old": preview}
    assert same("cleaner_ticket_space", tickets, preview, lambda: 2., 1, 8)
    assert tickets == {}
    tickets.update(a=preview, b=SimpleNamespace(user_id=8, item_id="y", expires=5.))
    for messages, stamp in (([], "a"), (["x"], "b"), (["x"], "a")):
        result = same("cleaner_ticket_take", tickets, "a", conn, "x", ("m", messages), lambda: 3., lambda _: stamp)
    assert result is preview and "a" not in tickets
    same("cleaner_ticket_forget", tickets, 7, None)
    assert "b" in tickets
    same("cleaner_ticket_expire", tickets, lambda: 5.)
    assert not tickets


def test_cleaner_cleanup_routing_and_changed_credentials():
    for route in (True, False):
        for code in (200, 204, 401, 403, 404, 429, 500):
            same("cleaner_cleanup_status", code, route)
        row = dict(base_url="https://example.test", route=route, remote_id="chat")
        same("cleaner_cleanup_request", row, "value")
        for sql, args in same("cleaner_retry_queries", list(range(1001)), route, 5.):
            assert sql.count("?") == len(args)
    previous = {"base_url": "a", "key": "value", "web": True}
    for forced in (True, False):
        for base in ("a", "b", ""):
            for key in (None, "new"):
                same("cleaner_changed_settings", previous, base, key, forced, None)
    for raw in ("", "a/b", "a/b/shared", "a/b/", "a/b/shared/", "a/b/other", "я/b", "a/" + "x"*129):
        same("cleaner_journal", raw, "shared")
        same("cleaner_identifier", raw, 128)
        same("cleaner_manual_owner", {"owner": raw})
