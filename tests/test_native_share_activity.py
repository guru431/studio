"""Совместимость ссылок и напоминаний с эталоном."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_public_access_filter_and_refresh_preserve_lifetime():
    feeds = {"images": "SELECT 2", "videos": "SELECT 3"}
    def policy(table):
        return f"policy({table})"

    rules, live = same("share_live_filter", feeds, policy)
    assert all(f"(s.item_kind = '{kind}' AND {rule})" in live for kind, rule in rules.items())
    for expired in (False, True):
        same("share_visitor_query", live, "hash", lambda: 10, expired)
    same("share_view_writes", "s", "d", 3, 10)
    for current in (None, {"id": "prior"}):
        for days in (None, 7):
            new = "digest", b"sealed", "pin hash", 2.5, days
            same("share_writes", 3, "new", {"chat_id": "c"}, current, (b"data", "stub", None), new, ["a", "b", "a"])
    sid, queries, files = same("share_writes", 1, "new", {}, {"id": "prior"}, (b"data", "stub", None), None, ["a"])
    assert sid == "prior" and files == [("prior", "a")] and len(queries) == 2


def test_pending_expiration_and_notifications():
    rows = [dict(id=pid, message_id=f"m{pid}", created=created, seen=0, kind="ask", chat_id="c", resolved=None)
            for pid, created in enumerate((2, 5, 6), 1)]
    for row in [None, *rows]:
        for action in ("answer", "run"):
            same("pending_status", row, action, {"ask": ("answer", "refuse")}, lambda: 10, 5)
    same("pending_queries", 10, 5)

    def run(api):
        expired = []
        sent = {4: {}}
        view = api.pending_cards(rows, lambda: 10, 5, expired.append, lambda r, col: {"question": col}, ("question",))
        api.pending_prune(sent, rows)
        yield view, expired, dict(sent)
        for t in (9, 10, 11, 12, 14):
            yield api.pending_targets(sent, rows[1], {"a": 2, "b": 1, "c": 2}, {"b"}, {"c"}, (t, 8, 2))
        yield sent

    assert list(run(core)) == list(run(reference))
