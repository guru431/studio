"""Поколения записей привязаны к учётке и времени жизни конкретного подключения к БД."""
from weakref import WeakValueDictionary

import pytest

from studio_native import core


def test_nested_barriers_invalidate_only_older_captures():
    db = object()
    epoch = core.CreationEpoch(db, 3)
    old = epoch.snapshot()
    assert not epoch.blocked(old)
    epoch.begin()
    during = epoch.snapshot()
    epoch.begin()
    epoch.end()
    assert epoch.blocked(None) and epoch.blocked(old)
    epoch.end()
    assert epoch.blocked(old) and epoch.blocked(during)
    assert not epoch.blocked(epoch.snapshot())
    assert not core.CreationEpoch(db, 4).blocked(old)
    assert core.CreationEpoch(object(), 3).blocked(old)
    with pytest.raises(RuntimeError):
        epoch.end()


def test_registry_releases_idle_user_after_last_job():
    registry = WeakValueDictionary()
    snapshot = core.CreationEpoch(object(), 1).snapshot()
    registry[1] = snapshot[0]
    assert registry[1] is snapshot[0]
    del snapshot
    assert 1 not in registry
