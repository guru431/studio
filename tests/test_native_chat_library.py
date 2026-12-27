from types import SimpleNamespace

import pytest

from studio_native import core, reference


pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_member_project_card_and_dialog_redaction():
    body = SimpleNamespace(name=" Без проекта ", context="Личный текст ", description=" Д ", memory_on=False)
    assert same("chat_project_fields", body, None) is None
    assert same("chat_project_fields", body, "Inbox") == ("Inbox", "Д", "Личный текст", False)
    row = dict(id="x", name="Проект", created=0, context="Личный текст", description="", inbox=0, user_id=1,
               pinned=True, memory_on=0, members=2, role="editor")
    assert same("chat_project_card", dict(row, inbox=1), True)["memory_on"]
    owner, member = same("chat_project_list", [row, dict(row, user_id=2)], 1, True)["items"]
    assert owner["context"] and not owner["memory_on"]
    assert not ({"member_count", "memory_on", "context"} & member.keys())
    same("chat_member_preview", [{"title": "a", "writable": 0}], [1, 2, 3], 8, 1, 1, "viewer")
    msg = dict(role="user", content="secret\n\nok", skill='{"name":"n","chars":6}')
    messages = same("shared_dialog", "Диалог", [msg, dict(msg, skill="{")])["messages"]
    assert [m["content"] for m in messages] == ["ok", ""]


def test_library_values_and_additive_upgrade():
    for invalid in ("", " \t", "test\0", "\ud800"):
        for api in (core, reference):
            with pytest.raises(ValueError):
                api.library_text(invalid, True)
    assert same("library_text", "  📋\n", True) == "  📋\n"
    same("library_role_defaults", {"en": [("key", "n", "text")]}, 5.)
    items = [SimpleNamespace(key=k, name="n", description="d", text="t", scope="chat", quick=True, parts=False)
             for k in ("a", "b", "c")]
    existing = [{"position": 3, "builtin": "a"}]
    assert len(same("library_skill_defaults", "ru", items, None, (), 100)) == 3
    assert same("library_skill_defaults", "ru", items, existing, ("a", "c"), 2)[0][-1] == 4
    assert same("library_skill_defaults", "ru", items, existing, ("a", "c"), 1) == []


def test_project_sources_and_archive_mapping():
    updates, attachments = same("project_file_bindings", 1, "m", [("a", "f")], ["a-1"], ["id"], 0.)
    assert updates == [("a-1", "f", 1)] and attachments[0][-1] == "a"
    folder = dict(id="a", root="a", user_id=2, parent_id="top", name="папка", created=9., mtime=None, media_id=None,
                  source_section=None, sources="[]", ttl_days=None, protected=0)
    file = dict(folder, id="b", parent_id="a", name="file", media_id="m", mtime=0., ttl_days=3)
    mapping = same("project_trash_bindings", [folder, file], {"a": "x", "b": "y"}, 10., 1, "project")
    assert mapping[0][6] == "top" and mapping[1][6] == "x"
    assert same("project_chat_selection", [file], ["chat-b"]) == [file]
    assert same("project_chat_selection", [dict(file, protected=1)], ["chat-b"]) is None
    entries = same("project_zip_tree", [folder, file], lambda parent: [file],
                   lambda row, mid, strict: "selected" if strict else "nested", True)
    assert entries == [("папка/", None, 9.), ("папка/file", "nested", 0.), ("file", "selected", 0.)]
    for api in (reference, core):
        children = iter([[folder]])
        with pytest.raises(RecursionError):
            api.project_zip_tree([folder], lambda parent: next(children), None, False)


def test_upload_reservations_duplicate_and_missing_chunks():
    key = ("p", None, "file", 100, "digest")
    prior = dict(key=key, busy=False)
    assert same("project_upload_mode", {1: prior}, 1, key, 64, 100) == "resume"
    assert same("project_upload_mode", {1: dict(prior, busy=True)}, 1, key, 0, 100) == "busy"
    for count in (3, 4):
        same("project_upload_mode", {i: prior for i in range(count)}, 7, key, 0, 100)
    item = dict(offset=0, hashes=[])
    action, digest = same("project_block_action", item, b"abc", 0, 3)
    assert action == "append"
    item.update(offset=3, hashes=[digest])
    assert same("project_block_action", item, b"abc", 0, 3)[0] == "repeat"
    assert same("project_block_action", item, b"xyz", 0, 3)[0] == "mismatch"
    assert same("project_block_action", item, b"abc", 6, 3)[0] == "retry"
