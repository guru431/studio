"""Anthropic Messages через существующий WebSocket моста. Внешний ключ остаётся на сервере."""
import asyncio
import contextlib
import re
from dataclasses import dataclass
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
from studio_native import core

MAX_BODY = 48 * 1024 * 1024
PATHS = ("/v1/messages", "/v1/messages/count_tokens")
ID = re.compile("[0-9a-f]{32}")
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


@dataclass
class Incoming:
    turn: str
    queue: asyncio.Queue
    task: asyncio.Task
    purpose: str | None = None
    size: int = 0
    parts: int = 0
    complete: bool = False


def _probe_body(kind, model):
    encoded = None
    if kind == "vision":
        import io
        from PIL import Image
        image = io.BytesIO()
        Image.new("RGB", (64, 64), "blue").save(image, format="PNG")
        encoded = core.base64_text(image.getvalue())
    return core.cli_probe(kind, model, encoded)


async def probe(uid, kind=None):
    """Запрос самого моста. Сервер сам задаёт его содержимое и предел ответа."""
    if not studio_cli.allowed(uid):
        return None
    row = state.DB.execute("SELECT settings, token_enc FROM studio_cli").fetchone()
    config = studio_cli.Config.model_validate_json(row["settings"])
    vision = studio_cli.vision() if kind == "vision" else None
    if kind == "vision" and not vision:
        return {"warning": "policy"}
    model = vision if vision and vision != "main" else config.model
    if not studio_cli.gateway(config.api_url):
        return {"warning": "policy"}
    try:
        response = await upstream.request(
            SimpleNamespace(id="studio_cli"), "POST", config.api_url + PATHS[0],
            headers={"anthropic-version": "2023-06-01"}, auth="Bearer " + security.decrypt(row["token_enc"]),
            json=_probe_body(kind, model),
            timeout=min(30, config.timeout_ms / 1000))
        if not studio_cli.allowed(uid):
            return None
        status = response.status_code
        content = core.cli_probe_content(status, response.json() if status == 200 else None)
        if isinstance(content, str):
            return {"warning": content}
        if (state.DB.execute("SELECT settings, token_enc FROM studio_cli").fetchone() != row
                or kind == "vision" and studio_cli.vision() != vision):
            return {"warning": "changed"}
        if warning := core.cli_warning(content, kind):
            return {"warning": warning}
        return {"model": model, "context": config.context}
    except InvalidToken:
        return {"warning": "auth"}
    except (ValueError, RecursionError, TimeoutError, httpx.HTTPError, upstream.UpstreamRefused):
        return {"warning": "network"}


def authorize(link, turn, purpose=None):
    import project_access
    row = state.DB.execute(
        "SELECT t.user_id, t.project, c.settings, c.token_enc FROM studio_cli_turns t"
        " JOIN agents a ON a.id=t.agent_id JOIN users u ON u.id=a.user_id JOIN studio_cli c ON c.enabled=1"
        " WHERE t.agent_id=? AND t.turn=? AND t.created>? AND a.key_hash=? AND NOT u.disabled",
        (link.agent_id, turn, clock.NOW() - 86400, link.key_hash)).fetchone()
    if not row or not studio_cli.available(row["user_id"], link.user_id):
        raise PermissionError
    uid, pid = row["user_id"], row["project"]
    project_access.agent(uid, link.agent_id, pid)
    if project_access.role(uid, link.agent_id, pid) == "viewer":
        raise PermissionError
    config = studio_cli.Config.model_validate_json(row["settings"])
    if not studio_cli.gateway(config.api_url):
        raise PermissionError
    if getattr(link, "hello", {}).get("android_v1"):
        if uid != link.user_id or purpose not in ("agent", "vision"):
            raise PermissionError
        if purpose == "vision":
            target = studio_cli.vision()
            if not target:
                raise PermissionError
            if target != "main":
                config.model = target
    elif purpose is not None:
        raise PermissionError
    return config, row["token_enc"]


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
        for request in self.pending.values():
            request.task.cancel()
        self.discarding.clear()
        for task in self.replies:
            task.cancel()

    async def _busy(self, rid):
        with contextlib.suppress(Exception):
            await self.link.send({"t": "studio_api", "id": rid, "status": 429, "end": True})

    def _finished(self, rid):
        global buffered
        request = self.pending.pop(rid)
        buffered -= request.size
        self.size -= request.size

    def receive(self, frame):
        global buffered, refusals
        part = core.cli_part(frame, self.pending, self.discarding,
                             min(LINK_BUDGET - self.size, PROCESS_BUDGET - buffered),
                             (PART_CHARS, PARTS_MAX, PENDING_MAX, PER_TURN))
        if part is None:
            return
        rid, action, first, complete = part
        request = self.pending.get(rid)
        if action != "accept":
            if action != "cancel":
                refusals += 1
            if request and action != "invalid":
                request.task.cancel()
            if action == "cancel":
                return
            if action != "busy":
                raise ValueError
            reply = self.background(self._busy(rid))
            self.replies.add(reply)
            reply.add_done_callback(self.replies.discard)
            return
        if first is not None:
            queue = asyncio.Queue(PARTS_MAX)
            task = self.background(self._request(rid, first, queue))
            request = self.pending[rid] = Incoming(first["turn"], queue, task, first["purpose"])
            task.add_done_callback(lambda _: self._finished(rid))
        chunk = frame["body"]
        request.parts += 1
        request.size += len(chunk)
        request.complete = complete
        self.size += len(chunk)
        buffered += len(chunk)
        request.queue.put_nowait((chunk, complete))

    async def _request(self, rid, first, queue):
        async def send(**fields):
            await self.link.send({"t": "studio_api", "id": rid, **fields})

        status = 400
        try:
            path, turn, beta, purpose = core.cli_route(first, PATHS)
            initial, _ = authorize(self.link, turn, purpose)
            chunks = []
            async with asyncio.timeout(300):
                while True:
                    chunk, complete = await queue.get()
                    chunks.append(chunk)
                    if complete:
                        break
            async with DECODE_SLOTS:
                body = await async_file.file_io(_payload, chunks, purpose)
            del chunks, chunk
            config, token = authorize(self.link, turn, purpose)
            headers = core.cli_request(body, path, beta, purpose, initial, config)
            url = config.api_url + path
            timeout = config.timeout_ms / 1000
            status = 502
            async with upstream.stream(SimpleNamespace(id="studio_cli"), "POST", url, headers=headers,
                                       auth="Bearer " + security.decrypt(token), json=body, timeout=timeout) as response:
                if response.status_code != 200:
                    # Ошибки провайдера могут содержать ключ или служебный адрес.
                    status = response.status_code if 400 <= response.status_code <= 599 else 502
                else:
                    stream = response.headers.get("content-type", "").startswith("text/event-stream")
                    await send(status=200, stream=stream)
                    async for block in response.aiter_bytes():
                        for start in range(0, len(block), 65536):
                            await send(data=core.base64_text(block[start:start + 65536]))
                    await send(end=True)
                    return
        except (HTTPException, PermissionError, InvalidToken):
            status = 403
        except (ValueError, RecursionError, TimeoutError, httpx.HTTPError, upstream.UpstreamRefused):
            pass
        except Exception:
            status = 502
        with contextlib.suppress(Exception):
            await send(status=status, end=True)
