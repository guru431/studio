"""Совместимость ролей, навыков и файлов проекта с эталоном."""
from types import SimpleNamespace as Record

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_library_slots_defaults_updates_and_quick_actions():
    for skills in (False, True):
        for owner in (None, "en"):
            same("library_defaults_query", owner, skills)
            same("library_position", owner or 2, skills, owner is not None)
    for scope in (None, "agents"):
        same("library_skills_query", 1, scope, {"agents": ("agents", "both")})
    body = Record(lang="en", name="name", description="", scope="agents", text="text", quick=False, parts=True)
    for uid in (None, 2):
        same("library_role_create", uid, "id", "n", "t", 2, 10)
        same("library_role_update", vars(body), None, "new", 10, "id", uid is None)
        for position in (None, 0):
            same("library_skill_write", body, 1, uid, position, 10)
    same("library_prior_buttons", [("a", "One"), ("b", "Two")])


def test_skill_visibility_and_project_memory():
    found = {"scope": "agents", "text": "skill", "parts": True, "name": "a"}
    for skill in (None, found, dict(found, scope="chat")):
        for keep in (False, True):
            same("chat_skill_choice", Record(text="text", skill_keep=keep), skill, None, ("chat", "both"))
    for project in ("p", None):
        for rows in ([], [{"id": "abcdefghijk", "text": "a"}]):
            same("chat_memory_block", project, rows, "memory", (200, 30, "…"), "empty")


def test_walk_preserves_depth_first_order_and_stops_before_unrequested_branches():
    def run(api):
        visits = []

        def children(parent, prefix):
            visits.append(parent)
            entries = {None: [("a", None), ("b", 3), ("later", None)], "a": [("a1", 1), ("a2", 2)], "later": []}
            return [(prefix + name + ("" if mid else "/"), {"id": name}, mid) for name, mid in entries[parent]]

        it = api.ProjectWalk(1, None, "", children, lambda uid, mid: mid != 2, lambda uid, mid: mid == 3)
        assert not visits
        assert next(it)[0] == "a/a1"
        assert visits == [None, "a"]
        assert not list(it)
        return visits

    assert run(core) == run(reference)
    same("personal_project_query", 2, "c")


def test_chat_table_access_scope_and_delimiter():
    for check in (True, False):
        same("chat_table_query", Record(chat_id="c", user_id=2), 500, check)
    same("chat_table_result", "site\tvalue\nA\t1.5\nB\t1\n", "sheet.TSV",
         {"column": "value", "group_by": "site"}, 500)
