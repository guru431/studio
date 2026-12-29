from types import SimpleNamespace
import json

import pytest

from studio_native import core


def test_replacement_releases_key_and_discards_mirror_state_in_order(golden):
    new = dict(id=19, key_hash="test", has_pin=0, projects_root="", cc_version=None, last_seen=15, platform="linux")
    golden(core.agent_replacement_query, 19, 100)
    changes = golden(core.agent_replacement_writes, 7, new)
    assert changes[2] == ("DELETE FROM agents WHERE id = ?", (19,))
    assert changes[3][1][-1] == 7 and changes[4][1] == (7, 7) and changes[5][1] == (7,)
    golden(core.agent_key_write, 1, new, "changed")
    rows = [dict(id=i, user_id=i+1) for i in range(3)]
    links = {i: SimpleNamespace(hello={"studio": flag}) for i, flag in enumerate([True, False, 1])}
    assert core.cli_device_owners(rows, links, True, bool) == {1}


def test_install_ticket_expiry_and_purpose():
    def ticket(purpose, when):
        return lambda _: json.dumps([purpose, "session", when]).encode()

    assert core.agent_installer("Bearer tok", 150, 100, ticket("linux-install", 51)) == "session"
    for purpose, issued in [("other", 110), ("linux-install", 50), ("linux-install", 151)]:
        with pytest.raises(ValueError):
            core.agent_installer("Bearer tok", 150, 100, ticket(purpose, issued))


def test_history_and_emergency_have_different_scopes(golden):
    first, last = golden(core.history_deletions, 4)
    emergency = golden(core.emergency_deletions, 4)
    assert all(args == (4,) for _, args in first + last + emergency)
    assert not any("security_events" in sql or "DELETE FROM agents" in sql for sql, _ in first + last + emergency)
    assert any("push_subs" in sql for sql, _ in emergency)
    assert all("push_subs" not in sql for sql, _ in last)
    assert all("chat_project_files" not in sql for sql, _ in first)
    assert any("chat_project_files" in sql for sql, _ in last)
    assert core.revoked_notices(1, 0, 3) == [('project_member_remove', None), ('file_link_revoke', 'all')]
    golden(core.account_history_counts, 4, 9)
    for selected in (None, "", "invalid,chat,video,chat"):
        golden(core.account_export_selection, ("video", "chat"), selected)
