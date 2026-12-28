"""Совместимость контекстов Cleaner и очереди удаления с эталоном."""
from types import SimpleNamespace as Record

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_context_writes_keep_routed_contexts_and_changed_parents_separate():
    for resource in ("chat", "probe", "translate", "manual"):
        for route in (False, True):
            if route and resource == "manual":
                continue
            same("cleaner_parent", resource, "row", None if route else 7, route)
            for changed in (False, True):
                queries = same("cleaner_context_writes", (resource, "row", 1), "id", 7, "remote",
                               ("base", b"sealed"), 123, (route, changed))
                assert len(queries) == 1 + (route and not changed)
                assert ("cleaner_deletions" in queries[0][0]) == changed
    same("cleaner_manual_rollback", "i", 1, "url", b"data", 123)
    same("cleaner_policy_value", b"blob", {"forced": True, "web": False})


def test_queue_budget_failure_delays_and_rejected_key():
    def run(api):
        plan = api.CleanerPurge(2, 60, 3600, 86400)
        first = dict(base_url="one", route=1, queued=0, id="a")
        second = dict(first, id="b", base_url="two")
        now = lambda: 10
        yield plan.batch(now, 10)
        yield plan.begin(first, "one")
        yield plan.refuse(first, "one")
        yield plan.batch(now, 10)
        yield plan.begin(first, "one")
        for reason in ("token", "retry", "network", "throttle", "address"):
            yield plan.later(first, reason, now)
        yield plan.visit(first), plan.visit(second)
        yield plan.begin(second, "one")
        yield plan.refuse(second, "one")
        yield plan.batch(now, 10)

    expected = list(run(reference))
    assert list(run(core)) == expected
    assert expected[-1] is None
    same("cleaner_stalls", [{"base_url": "one", "n": 2}])


def test_locks_shared_across_waiters_and_redaction_requires_deliverable_text():
    for api in (core, reference):
        locks = {}
        lock = api.cleaner_route_lock(locks, "x", object)
        assert lock is api.cleaner_route_lock(locks, "x", object)
        api.cleaner_route_unlock(locks, "x")
        assert locks == {"x": (lock, 1)}
        api.cleaner_route_unlock(locks, "x")
        assert not locks
    for result in ({"status": "queued"}, {"status": "running"}, {"sanitized": "x"},
                   {"deliverable": True, "sanitized": "a"}):
        for job in ("a1", "x-", None):
            same("cleaner_redaction", result, job, 1, lambda: 0)
            same("cleaner_redaction", result, job, 1, lambda: 1)
    for kind in ("openai", "srvllm"):
        conn = Record(kind=kind, cleaner=False, s06=False, via_cleaner=False)
        same("cleaner_should_route", conn, lambda _: True, lambda: True)
