from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_agent_session_drafts_and_updates():
    for draft in (True, False):
        same("agent_chat_insert", 1, 2, "p", "c", 30, "codex", draft)
        same("agent_chat_state", (1, 2, "p", "c"), "open", "claude", 50, draft)
    same("agent_chat_listing", {"items": []}, [], (1, "p"), False, {})


def test_tabs_for_owner_and_member_preserve_neighbor_and_order():
    row = dict(tabs='["a","b","c"]', active="b")
    for member in (False, True):
        for op in ("open", "close", "place", "move", "pin", "panel"):
            body = SimpleNamespace(op=op, aid=2, pid="p", chat="b", index=2, pinned=True, view="files")
            read = same("workspace_read", 7, body, member)
            if op in ("place", "panel"):
                assert read is None
            previous = ('[]',) if op == "pin" else row
            writes, cleanup = same("workspace_writes", 7, body, member, previous, 31, 20, 100)
            assert writes and bool(cleanup) == (op == "open")
    rows = [dict(row, member=0, user_id=7), dict(row, member=1, user_id=9)]
    writes = same("workspace_drop", 2, "p", "b", rows)
    assert len(writes) == 2 and "code_tabs" in writes[0][0] and "code_member_tabs" in writes[1][0]


def test_cli_turn_completion_tied_to_agent_project_and_chat():
    turn = "f"*32
    args = dict(chat="c", project="p")
    same("cli_turn_open", 3, 5, args, turn, 100)
    assert args["studio_turn"] == turn
    assert same("cli_turn_end", 5, "invalid", ("p", "c"), None) == []
    assert len(same("cli_turn_end", 5, turn, None, None)) == 1
    writes = same("cli_turn_end", 5, turn, ("p", "c"), lambda: 10)
    assert writes[0][1] == (10, 10, 5, turn, "p", "c")
    assert writes[1][1] == (5, turn, "p", "c")
