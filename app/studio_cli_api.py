"""Anthropic Messages через существующий WebSocket моста. Внешний ключ остаётся на сервере."""
import asyncio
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


authorize = core.cli_authorize
_payload = core.cli_parse_request

#: Части одного POST упорядочены каналом, ожидание шлюза не блокирует обычные просьбы моста.
Relay = core.CliRelay
