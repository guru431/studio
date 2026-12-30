"""Anthropic Messages через существующий WebSocket моста. Внешний ключ остаётся на сервере."""
import asyncio
import contextlib
from types import SimpleNamespace

import httpx
from cryptography.fernet import InvalidToken
from fastapi import HTTPException

import clock
import async_file
import security
import state
import studio_cli
import upstream
from studio_native import core, execute

MAX_BODY = 48 * 1024 * 1024
PATHS = ("/v1/messages", "/v1/messages/count_tokens")
PART_CHARS = 4 << 20
PARTS_MAX = 16
JSON_VALUES_MAX = 2_000_000
PENDING_MAX = 24
PER_TURN = 4
LINK_BUDGET = 96 << 20
PROCESS_BUDGET = 192 << 20
DECODE_SLOTS = asyncio.Semaphore(2)
buffered = 0
refusals = 0


Incoming = core.CliIncoming


async def probe(uid, kind=None):
    """Запрос самого моста. Сервер сам задаёт его содержимое и предел ответа."""
    return await execute(core.cli_run_probe(uid, kind))


def authorize(link, turn, purpose=None):
    import project_access
    return core.cli_authorize_request(state.DB, link, turn, purpose, clock.NOW(), studio_cli, project_access)


def _payload(chunks, purpose=None):
    return core.cli_payload(chunks, purpose, MAX_BODY, JSON_VALUES_MAX)


class Relay:
    """Части одного POST упорядочены каналом. Ожидание шлюза не блокирует обычные просьбы моста."""

    def __init__(self, link, background):
        self.link = link
        self.background = background
        self.pending = {}
        self.discarding = {}
        self.replies = set()
        self.size = 0

    def close(self):
        core.cli_relay_close(self.pending, self.discarding, self.replies)

    async def _busy(self, rid):
        with contextlib.suppress(Exception):
            await self.link.send(core.cli_response(rid, {"status": 429, "end": True}))

    def _finished(self, rid):
        global buffered
        buffered = core.cli_relay_finish(self, rid, buffered)

    def _start(self, rid, first):
        queue = asyncio.Queue(PARTS_MAX)
        task = self.background(self._request(rid, first, queue))
        task.add_done_callback(lambda _: self._finished(rid))
        return Incoming(first["turn"], queue, task, first["purpose"])

    def receive(self, frame):
        global buffered, refusals
        limits = PART_CHARS, PARTS_MAX, PENDING_MAX, PER_TURN
        buffered, rejected = core.cli_relay_receive(self, frame, buffered, (LINK_BUDGET, PROCESS_BUDGET), limits)
        if rejected is not None:
            refusals += 1
            core.cli_busy_reply(self, rejected)

    async def _request(self, rid, first, queue):
        status = 400
        try:
            exchange = core.CliExchange(self.link, first, PATHS, authorize)
            async with asyncio.timeout(300):
                await execute(core.cli_receive_parts(exchange, queue))
            async with DECODE_SLOTS:
                body = await async_file.file_io(exchange.decode, MAX_BODY, JSON_VALUES_MAX)
            url, headers, token, timeout = exchange.prepare(self.link, body, authorize)
            status = 502
            async with upstream.stream(SimpleNamespace(id="studio_cli"), "POST", url, headers=headers,
                                       auth="Bearer " + security.decrypt(token), json=body, timeout=timeout) as response:
                result = await execute(core.cli_forward_response(response, self.link, rid))
                if result == 200:
                    return
                status = result
        except (HTTPException, PermissionError, InvalidToken):
            status = 403
        except (ValueError, RecursionError, TimeoutError, httpx.HTTPError, upstream.UpstreamRefused):
            pass
        except Exception:
            status = 502
        with contextlib.suppress(Exception):
            await self.link.send(core.cli_response(rid, {"status": status, "end": True}))
