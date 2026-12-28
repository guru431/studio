"""Invalidate in-flight creation when history is wiped or an account is disabled.

All checks and epoch changes run on the service event loop. Requests and their
background jobs retain an epoch through ContextVar; idle users leave no registry
entry. The DB identity also keeps independent application lifespans isolated.
"""
from contextvars import ContextVar
from weakref import WeakValueDictionary

from fastapi import HTTPException

import state
from studio_native import core


_EPOCHS: WeakValueDictionary[tuple[int, int], core.CreationEpoch] = WeakValueDictionary()
_CURRENT: ContextVar[tuple[core.CreationEpoch, int, bool] | None] = ContextVar("creation_operation", default=None)


def _epoch(user_id: int) -> core.CreationEpoch:
    return core.creation_epoch(_EPOCHS, state.DB, user_id)


def check(user_id: int, *, allow_disabled: bool = False) -> None:
    """Check before writing user data. Only administrative deletion accepts an inactive target."""
    issue = core.creation_check(_EPOCHS, state.DB, user_id, _CURRENT.get(), allow_disabled)
    if issue == "login":
        raise HTTPException(401, {"code": "login", "message": "нужен вход"})
    if issue == "history_changed":
        raise HTTPException(409, {"code": "history_changed", "message": "история очищена или очищается — повторите действие"})


def snapshot(user_id: int) -> tuple:
    """The user's epoch as it is now."""
    return _epoch(user_id).snapshot()


def capture(user_id: int) -> tuple:
    """Epoch of a job put in a per-user queue: the request's one (`auth.guard`), outside a request — the
    current one. The queue runner runs each job under its own epoch (`restore`), not under the epoch of
    whoever started the runner."""
    return core.creation_capture(_EPOCHS, state.DB, user_id, _CURRENT.get())


def restore(captured: tuple):
    return core.CreationBinding(_CURRENT, captured)


def bind(user_id: int):
    """Capture before reading a request body or awaiting conversion/upstream."""
    return restore(snapshot(user_id))


def barrier(user_id: int):
    """Invalidate previous creation and reject new writes until cleanup finishes."""
    return _epoch(user_id)
