"""Invalidate in-flight creation when history is wiped or an account is disabled.

All checks and epoch changes run on the service event loop. Requests and their
background jobs retain an epoch through ContextVar; idle users leave no registry
entry. The DB identity also keeps independent application lifespans isolated.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from weakref import WeakValueDictionary

from fastapi import HTTPException

import state
from studio_native import core


_EPOCHS: WeakValueDictionary[tuple[int, int], core.CreationEpoch] = WeakValueDictionary()
_CURRENT: ContextVar[tuple[core.CreationEpoch, int, bool] | None] = ContextVar("creation_operation", default=None)


def _epoch(user_id: int) -> core.CreationEpoch:
    key = (id(state.DB), user_id)
    epoch = _EPOCHS.get(key)
    if epoch is None:
        epoch = core.CreationEpoch(state.DB, user_id)
        _EPOCHS[key] = epoch
    return epoch


def check(user_id: int, *, allow_disabled: bool = False) -> None:
    """Check before writing user data. Only administrative deletion accepts an inactive target."""
    user = state.DB.execute("SELECT disabled FROM users WHERE id = ?", (user_id,)).fetchone()
    if user is None or (user["disabled"] and not allow_disabled):
        raise HTTPException(401, {"code": "login", "message": "нужен вход"})
    if _epoch(user_id).blocked(_CURRENT.get()):
        raise HTTPException(409, {"code": "history_changed", "message": "история очищена или очищается — повторите действие"})


def snapshot(user_id: int) -> tuple:
    """The user's epoch as it is now."""
    return _epoch(user_id).snapshot()


def capture(user_id: int) -> tuple:
    """Epoch of a job put in a per-user queue: the request's one (`auth.guard`), outside a request — the
    current one. The queue runner runs each job under its own epoch (`restore`), not under the epoch of
    whoever started the runner."""
    current = _CURRENT.get()
    if current is not None and current[0].user_id == user_id:
        return current
    return snapshot(user_id)


@contextmanager
def restore(captured: tuple):
    token = _CURRENT.set(captured)
    try:
        yield
    finally:
        _CURRENT.reset(token)


@contextmanager
def bind(user_id: int):
    """Capture before reading a request body or awaiting conversion/upstream."""
    with restore(snapshot(user_id)):
        yield


@contextmanager
def barrier(user_id: int):
    """Invalidate previous creation and reject new writes until cleanup finishes."""
    epoch = _epoch(user_id)
    epoch.begin()
    try:
        yield
    finally:
        epoch.end()
