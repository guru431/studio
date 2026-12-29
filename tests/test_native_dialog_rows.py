"""Сверка списка диалогов, сборки запроса и ссылок в скопированной ветке."""
import json
from types import SimpleNamespace

from studio_native import core


def test_readonly_dialogs_hide_details_and_keep_reclamation_marker(golden):
    row = dict(id="x", title="title", updated=2, project_id="p", writable=False, last_message_at=11, user_id=1)
    writable = dict(row, writable=True, project_id=None, connection_id=42, model="m", protected_used=0,
                    mcp_model_sid=None, pinned=False, asking=False, seen=1, role="assistant", status="done")
    first, second, third = golden(core.dialog_list, [row, dict(row, user_id=3), writable], 1,
                                lambda uid: "inbox", lambda r: False, track=True)["items"]
    assert first["can_reclaim"] and "can_reclaim" not in second and "model" not in first
    assert third["unread"] and third["project_id"] == "inbox"


def test_live_message_parts_and_saved_steps(golden):
    row = {"id": "m", "tools": '[{"kind":"old"}]'}
    task = SimpleNamespace(steps=[{"kind": "new"}], thought_out=lambda: ("t", 3), waited=lambda: 2,
                           recovery=None, content="c", reported_tokens=9, scan_state={}, card_wait=(0, 0))
    golden(core.message_parts, row, [{"id": 1}], {1: {"name": "a"}}, task, lambda s: s | {"x": 1}, None, lambda k, i: k, track=True)
    golden(core.message_parts, row, [{"id": 1}], None, None, None, lambda a: a, None, track=True)


def test_attachment_plan_and_duplicate_turns(golden):
    rows = [dict(id="a", name="x.TSV", kind="document", text=None, chars=7, cleaner_used=0, source_transcript_id=None),
            dict(id="b", name="photo", kind="image", text=None)]
    golden(core.pending_scans, rows, [dict(id="c"), dict(id="d")], ["c"], track=True)
    for limit in (6, 8):
        golden(core.pending_table, rows, limit, track=True)
    for expected in (None, ["a", "b"], ["b", "a"], []):
        golden(core.draft_files, rows, expected, track=True)
    messages = []
    golden(core.append_user, messages, "a", track=True)
    golden(core.append_user, messages, [dict(type="text", text="b"), dict(type="image_url", media_id="1")], track=True)
    body = SimpleNamespace(text=" ", attachment_ids=[], regenerate=False, edit=None, skill_id=None, skill_keep=False)
    assert golden(core.turn_check, body, [], [], 1, track=True) == "empty"
    golden(core.turn_signature, body, track=True)
    body.edit = SimpleNamespace(id="x", last_id="y", remove_attachment_ids=["a"])
    body.skill_keep = True
    assert golden(core.turn_check, body, rows, [], 1, track=True) == "attachments"
    golden(core.turn_signature, body, track=True)


def test_remap_only_knowledge_links_for_copied_attachments(golden):
    hits = [{"id": s} for s in ("attachment:a:1", "attachment:b:1", "attachment:a:2:extra", "kb:a:2")]
    steps = [dict(kind="knowledge", hits=hits), dict(kind="other", hits=hits)]
    rows = [dict(id="m", tools=json.dumps(steps)), dict(id="x", tools=None)]
    [(encoded, ident)] = golden(core.fork_references, rows, {"m": "new"}, {"a": "copy"}, track=True)
    assert ident == "new" and json.loads(encoded)[0]["hits"][0]["id"] == "attachment:copy:1"
    assert json.loads(encoded)[1]["hits"] == hits


def test_diff_pair_and_budget_limits(golden):
    for texts in (None, [None], ["abc"], ["before", "after"]):
        golden(core.dialog_diff, "file", [], texts, track=True)
    for usage in ({}, {"in": 0}, {"in": 100}, {"in": 2**120}):
        golden(core.observed_ratio, 300, usage, 10, (1.0, 5.0), track=True)
    for used in (None, 0, 10, 11):
        golden(core.usage_budget, 10, used, track=True)
