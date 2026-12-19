"""Отдельный профиль встроенного CLI и локальный вход Messages на время одного хода."""
import asyncio
import base64
import contextlib
import contextvars
import hmac
import os
import re
import secrets

import h11

from . import host, limits
from .errors import Refused

CURRENT = contextvars.ContextVar("studio_cli", default=None)
URLS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_BASE_URL", "CLAUDE_AGENT_API_BASE_URL")
MODELS = {"ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL", "CCR_CLAUDE_CODE_MODEL", "CODEXL_CLAUDE_CODE_MODEL",
          "ANTHROPIC_DEFAULT_FABLE_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
          "ANTHROPIC_DEFAULT_HAIKU_MODEL"}
NUMBERS = {"CLAUDE_CODE_MAX_CONTEXT_TOKENS", "CLAUDE_CODE_MAX_OUTPUT_TOKENS", "CLAUDE_CODE_AUTO_COMPACT_WINDOW",
           "API_TIMEOUT_MS"}
FLAGS = {"DISABLE_TELEMETRY", "DISABLE_COST_WARNINGS", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"}
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]/@+-]{0,299}")
MAX_BODY = 48 * 1024 * 1024
PART = 3 * 1024 * 1024


def validate(frame):
    settings = frame.get("studio_settings")
    env = settings.get("env") if isinstance(settings, dict) else None
    if (not isinstance(env, dict) or set(env) != MODELS | NUMBERS | FLAGS | {"CLAUDE_CODE_EFFORT_LEVEL"}
            or any(not isinstance(value, str) for value in env.values())
            or any(not MODEL.fullmatch(env[k]) for k in MODELS) or env["ANTHROPIC_MODEL"] != frame.get("model")
            or any(not re.fullmatch(r"[1-9]\d{0,8}", env[k]) for k in NUMBERS)
            or any(env[k] not in ("true", "false", "0", "1") for k in FLAGS)
            or env["CLAUDE_CODE_EFFORT_LEVEL"] not in limits.EFFORTS
            or frame.get("effort") not in (None, *limits.EFFORTS)
            or frame.get("op") == "turn" and not re.fullmatch("[0-9a-f]{32}", str(frame.get("studio_turn")))):
        raise Refused("invalid", "Проверьте параметры Studio CLI")
    return dict(env)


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
        clean = {k: v for k, v in inherited.items()
                 if not k.upper().startswith(("ANTHROPIC_", "CLAUDE", "CCR_", "CODEXL_", "PYTHON"))
                 and k.upper() not in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NODE_OPTIONS")}
        for name in ("CLAUDE_AGENT_SDK_VERSION", "CLAUDE_AGENT_SDK_CLIENT_APP", "CLAUDE_CODE_ENTRYPOINT",
                     "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS"):
            if name in inherited:
                clean[name] = inherited[name]
        return {**clean, **self.launch}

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
                request, body = await _read(conn, reader, self.token)
            if not self.env:
                await _failure(conn, writer, 503)
                return
            headers = dict(request.headers)
            path = request.target.partition(b"?")[0].decode("ascii")
            beta = headers.get(b"anthropic-beta", b"").decode("ascii")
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
            request = event
            headers = dict(event.headers)
            if (event.method != b"POST" or b"origin" in headers or
                    event.target.partition(b"?")[0] not in (b"/v1/messages", b"/v1/messages/count_tokens")
                    or not hmac.compare_digest(headers.get(b"authorization", b""), b"Bearer " + token.encode())):
                raise ValueError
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
        rid = frame.get("id")
        queue = self.pending.get(rid) if isinstance(rid, str) else None
        if queue is not None:
            if queue.full():
                self.pending.pop(rid)
                self.send({"t": "studio_api", "id": rid, "cancel": True})
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(None)
            else:
                queue.put_nowait(frame)

    def disconnect(self):
        for rid in list(self.pending):
            self.receive({"id": rid, "end": True, "status": 503})

    async def forward(self, turn, path, beta, body, conn, writer):
        rid = secrets.token_hex(16)
        queue = self.pending[rid] = asyncio.Queue(512)
        base = {"t": "studio_api", "id": rid}
        try:
            for start in range(0, len(body), PART):
                encoded = base64.b64encode(body[start:start + PART]).decode("ascii")
                if not self.send({**base, "turn": turn, "path": path, "beta": beta,
                                  "body": encoded, "more": start + PART < len(body)}):
                    raise OSError
            first = await queue.get()
            if not first or first.get("status") != 200:
                status = (first or {}).get("status")
                await _failure(conn, writer, status if type(status) is int and 400 <= status < 600 else 502)
                self.pending.pop(rid, None)
                return
            mime = "text/event-stream" if first.get("stream") else "application/json"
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
