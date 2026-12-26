"""Контракт выдачи ссылок проекта и участников с ядром Studio."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_link_walk_preserves_order_and_hides_root_and_media_ids():
    tree = {
        "root": [("a", "Папка", None), ("empty", "Пусто", None), ("b", "b.txt", "m2")],
        "a": [("nested", "📂", None), ("c", "c.txt", "m3")],
        "nested": [("d", "d.txt", "m4")],
        "empty": [],
    }
    expected = [("d", ("Папка/📂/d.txt", "m4")), ("c", ("Папка/c.txt", "m3")), ("b", ("b.txt", "m2"))]
    for engine in (reference, core):
        roots = iter([("root", "Корень", None)])
        entries = engine.project_link_entries(roots, lambda key: iter(tree[key]))
        assert list(entries.items()) == expected
        assert engine.project_link_listing("Корень", 1.5, None, entries) == {
            "name": "Корень", "expires": 1.5, "remaining": None,
            "items": [{"id": key, "name": name} for key, (name, _) in expected],
        }
        assert engine.project_link_entries([], tree.__getitem__) == {}
        assert engine.project_link_entries([("f", "Имя", "m")], tree.__getitem__) == {"f": ("Имя", "m")}


def test_link_walk_stops_on_a_cyclic_folder():
    root = [("root", "Корень", None)]
    for engine in (reference, core):
        branches = iter([root] * 10000)
        with pytest.raises(RecursionError):
            engine.project_link_entries(root, lambda key: next(branches, []))


def test_link_recipients_and_owner_card():
    logins = [" Straße ", "\u001cSTRASSE", " Å", "", "  ", "Å"]
    assert core.project_link_logins(logins) == reference.project_link_logins(logins) == {"strasse", "å"}
    args = ("id", "Папка", 44.5, 2, "selected", 1.5)
    assert core.project_link_card(*args) == reference.project_link_card(*args)


def test_members_keep_roles_and_integer_flags_in_query_order():
    rows = [dict(id=3, login="alice", disabled=1, role="editor", expires=None),
            dict(id=1, login="bob", disabled=0, role="viewer", expires=4.5)]
    source = [dict(row, private="hidden") for row in rows]
    result = core.project_members(iter(source))
    assert result == reference.project_members(iter(source)) == {"items": rows}
    assert all(type(item["disabled"]) is int for item in result["items"])
