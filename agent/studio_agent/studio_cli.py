"""Отдельный профиль встроенного CLI и локальный вход Messages на время одного хода."""
import asyncio
import base64
import contextlib
import contextvars
import os
import re
import secrets

import h11

from . import host, limits
from .native import core

CURRENT = contextvars.ContextVar("studio_cli", default=None)
URLS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_BASE_URL", "CLAUDE_AGENT_API_BASE_URL")
MODELS = {"ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL", "CCR_CLAUDE_CODE_MODEL", "CODEXL_CLAUDE_CODE_MODEL",
          "ANTHROPIC_DEFAULT_FABLE_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
          "ANTHROPIC_DEFAULT_HAIKU_MODEL"}
NUMBERS = {"CLAUDE_CODE_MAX_CONTEXT_TOKENS", "CLAUDE_CODE_MAX_OUTPUT_TOKENS", "CLAUDE_CODE_AUTO_COMPACT_WINDOW",
           "API_TIMEOUT_MS"}
FLAGS = {"DISABLE_TELEMETRY", "DISABLE_COST_WARNINGS", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"}
MODEL = re.compile(core.STUDIO_MODEL_PATTERN)
MAX_BODY = 48 * 1024 * 1024
PART = 3 * 1024 * 1024


def validate(frame):
    return core.studio_profile(frame, MODELS, NUMBERS, FLAGS, limits.EFFORTS)


@contextlib.contextmanager
def scope(runner, relay, frame=None):
    """Задачи хода и asyncio.to_thread наследуют свой ContextVar, окружение процесса не меняется."""
    profile = Profile(runner.choices.path.parent / ".claude", runner.cli_path.parent, relay, frame or {})
    token = CURRENT.set(profile)
    try:
        yield profile
    finally:
        CURRENT.reset(token)


class Profile:
    def __init__(self, path, binaries, relay, frame):
        self.path = path
        self.binaries = binaries
        self.relay = relay
        self.turn = frame.get("studio_turn")
        self.slots = asyncio.Semaphore(4)  # Общий предел обоих маршрутов одного хода на сервере.
        self.env = validate(frame) if frame.get("op") in ("state", "turn") else {}
        self.server = None
        self.clients = set()

    async def start(self):
        await asyncio.to_thread(host.private_dir, self.path, parents=True, exist_ok=True)
        self.token = secrets.token_urlsafe(32)
        self.server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        url = f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"
        self.launch = {**self.env, **dict.fromkeys(URLS, url), "ANTHROPIC_AUTH_TOKEN": self.token,
                       "CLAUDE_CONFIG_DIR": str(self.path), "DISABLE_AUTOUPDATER": "1",
                       "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST": "1",
                       "PATH": os.pathsep.join((str(self.binaries), os.environ.get("PATH", "")))}

    def environment(self, inherited):
        """Даже проба версии не должна унаследовать чужой вход, провайдера или профиль."""
        return core.studio_environment(inherited, self.launch)

    def close(self):
        if self.server:
            self.server.close()
        for client in self.clients:
            client.cancel()

    async def _client(self, reader, writer):
        task = asyncio.current_task()
        self.clients.add(task)
        conn = h11.Connection(h11.SERVER)
        try:
            async with asyncio.timeout(30):
                (path, beta), body = await _read(conn, reader, self.token)
            if not self.env:
                await _failure(conn, writer, 503)
                return
            async with asyncio.timeout(int(self.env["API_TIMEOUT_MS"]) / 1000), self.slots, self.relay.slots[path]:
                await self.relay.forward(self.turn, path, beta, body, conn, writer)
        except (OSError, ValueError, TimeoutError, h11.ProtocolError, asyncio.IncompleteReadError):
            if conn.our_state is h11.SEND_RESPONSE:
                with contextlib.suppress(OSError, h11.ProtocolError):
                    await _failure(conn, writer, 502)
        finally:
            self.clients.discard(task)
            writer.close()


async def _read(conn, reader, token):
    request = None
    body = bytearray()
    while True:
        event = conn.next_event()
        if event is h11.NEED_DATA:
            chunk = await reader.read(65536)
            if not chunk:
                raise ValueError
            conn.receive_data(chunk)
        elif isinstance(event, h11.Request):
            request = core.studio_request(event.method, event.target, dict(event.headers), token)
        elif isinstance(event, h11.Data):
            if len(body) + len(event.data) > MAX_BODY:
                raise ValueError
            body.extend(event.data)
        elif isinstance(event, h11.EndOfMessage):
            if not request or not body:
                raise ValueError
            return request, body
        else:
            raise ValueError


async def _failure(conn, writer, status):
    writer.write(conn.send(h11.Response(status_code=status, headers=[("Content-Type", "application/json"),
                                                                     ("Connection", "close")])))
    writer.write(conn.send(h11.Data(data=b'{"type":"error","error":{"type":"api_error","message":"Studio CLI gateway error"}}')))
    writer.write(conn.send(h11.EndOfMessage()))
    await writer.drain()


class Relay:
    """Пропуск локального CLI живёт в его процессе. В канал идут только данные Messages и идентификатор хода."""

    def __init__(self, send):
        self.send = send
        self.pending = {}
        # Один запрос контекста CLI даёт десятки count_tokens. Они не должны занять места для ответов.
        self.slots = {"/v1/messages/count_tokens": asyncio.Semaphore(4), "/v1/messages": asyncio.Semaphore(16)}

    def receive(self, frame):
        core.studio_receive(self.pending, self.send, frame)

    def disconnect(self):
        for rid in list(self.pending):
            self.receive({"id": rid, "end": True, "status": 503})

    async def forward(self, turn, path, beta, body, conn, writer):
        rid = secrets.token_hex(16)
        queue = self.pending[rid] = asyncio.Queue(512)
        base = {"t": "studio_api", "id": rid}
        try:
            core.studio_forward(self.send, base, turn, path, beta, body, PART)
            status, mime = core.studio_response(await queue.get())
            if status != 200:
                await _failure(conn, writer, status)
                self.pending.pop(rid, None)
                return
            writer.write(conn.send(h11.Response(status_code=200, headers=[("Content-Type", mime), ("Connection", "close")])))
            while True:
                frame = await queue.get()
                if not frame or "status" in frame:
                    raise OSError
                if frame.get("end"):
                    writer.write(conn.send(h11.EndOfMessage()))
                    await writer.drain()
                    self.pending.pop(rid, None)
                    return
                writer.write(conn.send(h11.Data(data=base64.b64decode(frame["data"], validate=True))))
                await writer.drain()
        finally:
            if self.pending.pop(rid, None) is not None:
                self.send({**base, "cancel": True})
