"""Сверка списка диалогов, сборки запроса и ссылок в скопированной ветке."""
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    original = deepcopy(args)
    expected = getattr(reference, name)(*original)
    actual = getattr(core, name)(*args)
    assert actual == expected
    assert args == original
    return actual


def test_readonly_dialogs_hide_details_and_keep_reclamation_marker():
    row = dict(id="x", title="title", updated=2, project_id="p", writable=False, last_message_at=11, user_id=1)
    writable = dict(row, writable=True, project_id=None, connection_id=42, model="m", protected_used=0,
                    mcp_model_sid=None, pinned=False, asking=False, seen=1, role="assistant", status="done")
    first, second, third = same("dialog_list", [row, dict(row, user_id=3), writable], 1,
                                lambda uid: "inbox", lambda r: False)["items"]
    assert first["can_reclaim"] and "can_reclaim" not in second and "model" not in first
    assert third["unread"] and third["project_id"] == "inbox"


def test_live_message_parts_and_saved_steps():
    row = {"id": "m", "tools": '[{"kind":"old"}]'}
    task = SimpleNamespace(steps=[{"kind": "new"}], thought_out=lambda: ("t", 3), waited=lambda: 2,
                           recovery=None, content="c", reported_tokens=9, scan_state={}, card_wait=(0, 0))
    same("message_parts", row, [{"id": 1}], {1: {"name": "a"}}, task, lambda s: s | {"x": 1}, None, lambda k, i: k)
    same("message_parts", row, [{"id": 1}], None, None, None, lambda a: a, None)


def test_attachment_plan_and_duplicate_turns():
    rows = [dict(id="a", name="x.TSV", kind="document", text=None, chars=7, cleaner_used=0, source_transcript_id=None),
            dict(id="b", name="photo", kind="image", text=None)]
    same("pending_scans", rows, [dict(id="c"), dict(id="d")], ["c"])
    for limit in (6, 8):
        same("pending_table", rows, limit)
    for expected in (None, ["a", "b"], ["b", "a"], []):
        same("draft_files", rows, expected)
    messages = []
    same("append_user", messages, "a")
    same("append_user", messages, [dict(type="text", text="b"), dict(type="image_url", media_id="1")])
    body = SimpleNamespace(text=" ", attachment_ids=[], regenerate=False, edit=None, skill_id=None, skill_keep=False)
    assert same("turn_check", body, [], [], 1) == "empty"
    same("turn_signature", body)
    body.edit = SimpleNamespace(id="x", last_id="y", remove_attachment_ids=["a"])
    body.skill_keep = True
    assert same("turn_check", body, rows, [], 1) == "attachments"
    same("turn_signature", body)


def test_remap_only_knowledge_links_for_copied_attachments():
    hits = [{"id": s} for s in ("attachment:a:1", "attachment:b:1", "attachment:a:2:extra", "kb:a:2")]
    steps = [dict(kind="knowledge", hits=hits), dict(kind="other", hits=hits)]
    rows = [dict(id="m", tools=json.dumps(steps)), dict(id="x", tools=None)]
    [(encoded, ident)] = same("fork_references", rows, {"m": "new"}, {"a": "copy"})
    assert ident == "new" and json.loads(encoded)[0]["hits"][0]["id"] == "attachment:copy:1"
    assert json.loads(encoded)[1]["hits"] == hits


def test_diff_pair_and_budget_limits():
    for texts in (None, [None], ["abc"], ["before", "after"]):
        same("dialog_diff", "file", [], texts)
    for usage in ({}, {"in": 0}, {"in": 100}, {"in": 2**120}):
        same("observed_ratio", 300, usage, 10, (1.0, 5.0))
    for used in (None, 0, 10, 11):
        same("usage_budget", 10, used)
