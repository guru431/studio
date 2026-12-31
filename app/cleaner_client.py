"""Cleaner client. All traffic uses Studio's allowlist, credential snapshots and server session.

Preview tickets are bounded, short-lived process memory. Remote contexts and deletion retries are
durable; deleting local history also schedules removal of its encrypted replacement table.
"""
import asyncio
import logging
import uuid
from cryptography.fernet import InvalidToken

import httpx
from fastapi import HTTPException

import clock
import connections
import security
import state
import upstream
from studio_native import core, execute, stream

log = logging.getLogger("studio")

TICKET_SECONDS = 540
#: живых билетов предпросмотра на учётку: сверх — вытесняется самый старый свой, другие учётки не страдают
USER_TICKETS = 8
#: всего билетов в процессе — защита памяти
TICKETS_MAX = 64
TICKETS: dict[str, "Preview"] = {}
LOCKS: dict[tuple, tuple[asyncio.Lock, int]] = {}


Preview = core.CleanerPreview


def refused(message: str, status=409):
    return HTTPException(status, {"code": "cleaner", "message": message})


async def call(conn, method, path, *, auth_message: str | None = None, preserve_missing: bool = False, **kwargs):
    kwargs.setdefault("timeout", httpx.Timeout(180, connect=15))
    return await execute(core.cleaner_client_request(conn, method, path, auth_message, preserve_missing, kwargs))


async def context(conn, resource: str, item_id: str) -> str:
    return await execute(core.cleaner_load_context(LOCKS, (resource, item_id, conn.id), conn))


async def prepare(conn, resource, item_id, model, messages, rules=(), *, local=False):
    return await execute(core.cleaner_prepare(conn, resource, item_id, model, messages, rules, local))


def remember(preview):
    return core.cleaner_remember(preview)


def forget(user_id, item_id=None):
    core.cleaner_ticket_forget(TICKETS, user_id, item_id)


def take(ticket, conn, item_id, model, messages):
    return core.cleaner_take(ticket, conn, item_id, model, messages)


def events(preview):
    return stream(core.cleaner_events(preview))


async def translate(conn, item_id, model, system, text, on_text):
    return await execute(core.cleaner_translate(conn, item_id, model, system, text, on_text))


async def redact(conn, resource, item_id, text):
    return await execute(core.cleaner_redact(conn, resource, item_id, text))


#: Удалений за проход. Строки берутся с запасом: строки отложенного в этом проходе адреса запросов не тратят.
PURGE_CALLS = 10
PURGE_ROWS = 100
#: Повтор после сбоя — через столько, сколько удаление уже ждёт (повторы удваивают паузу), в этих пределах;
#: счётчика попыток в схеме нет.
RETRY_MIN_SEC = 60
RETRY_MAX_SEC = 3600
#: Адрес убран из списка администратора или копия ключа не расшифровывается (сменён `STUDIO_DATA_KEY`):
#: сам не пройдёт — раз в сутки.
REFUSED_SEC = 86400


def _reject_key(base_url: str, route: int, token: str) -> int:
    """Отложить личный ключ на сутки, снять строки отозванного служебного ключа."""
    return core.cleaner_rejected_key(state.DB, base_url, route, token, security.decrypt, (InvalidToken, ValueError),
                                     (clock.NOW, REFUSED_SEC))


async def purge():
    """Любая неудача откладывает строку (`retry_at`), так что недоступный адрес не держит голову очереди;
    сбой сети, отказ списка, 429 и 403 строки прежнего вида откладывают весь адрес. При 401 (а для шлюза и 403)
    личный ключ откладывается на сутки, служебный снимается; прочие строки идут в том же проходе."""
    limits = PURGE_CALLS, RETRY_MIN_SEC, RETRY_MAX_SEC, REFUSED_SEC
    await execute(core.cleaner_purge(limits, PURGE_ROWS))


def stalled(user_id: int) -> list[dict]:
    """Свои отложенные после неудачи удаления по адресам — для «Хранилища»; чужие строки не считаются."""
    return core.cleaner_stalled_by_owner(state.DB, user_id, clock.NOW())


async def sweep():
    await execute(core.cleaner_sweep())
