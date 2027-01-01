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


_epoch = core.request_epoch

#: Check before writing user data. Only administrative deletion accepts an inactive target.
check = core.request_check_creation

#: The user's epoch as it is now.
snapshot = core.request_snapshot

#: Epoch of a job put in a per-user queue: the request's one (`auth.guard`), outside a request — the
#: current one. The queue runner runs each job under its own epoch (`restore`), not under the epoch of
#: whoever started the runner.
capture = core.request_capture
restore = core.request_restore

#: Capture before reading a request body or awaiting conversion/upstream.
bind = core.request_bind

#: Invalidate previous creation and reject new writes until cleanup finishes.
barrier = core.request_epoch
