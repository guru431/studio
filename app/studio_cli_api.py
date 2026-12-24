"""Anthropic Messages через существующий WebSocket моста. Внешний ключ остаётся на сервере."""
import asyncio
import base64
import contextlib
import json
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
    payload = {"model": model, "messages": [{"role": "user", "content": "OK"}], "max_tokens": 1}
    if kind == "tools":
        payload.update(max_tokens=64, tools=[{"name": "check", "description": "Check availability",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}}],
            tool_choice={"type": "tool", "name": "check"})
    if kind == "vision":
        import io
        from PIL import Image
        image = io.BytesIO()
        Image.new("RGB", (64, 64), "blue").save(image, format="PNG")
        payload["max_tokens"] = 16
        payload["messages"][0]["content"] = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                        "data": base64.b64encode(image.getvalue()).decode()}},
            {"type": "text", "text": "Name the color in one English word."}]
    return payload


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
        if response.status_code in (401, 403):
            return {"warning": "auth"}
        if response.status_code != 200:
            return {"warning": "model"}
        body = response.json()
        if not isinstance(body, dict) or body.get("type") != "message" or not isinstance(body.get("content"), list):
            return {"warning": "model"}
        if (state.DB.execute("SELECT settings, token_enc FROM studio_cli").fetchone() != row
                or kind == "vision" and studio_cli.vision() != vision):
            return {"warning": "changed"}
        parts = [part for part in body["content"] if isinstance(part, dict)]
        if kind == "tools" and not any(p.get("type") == "tool_use" and p.get("name") == "check"
                                       and p.get("input") == {} and p.get("id") for p in parts):
            return {"warning": "tools"}
        text = "".join(p["text"] for p in parts if isinstance(p.get("text"), str)).strip()
        if (kind == "vision" and text.lower().rstrip(".") != "blue") or (kind == "text" and not text):
            return {"warning": "model"}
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
    raw = b"".join(base64.b64decode(chunk, validate=True) for chunk in chunks)
    if len(raw) > MAX_BODY or raw.count(b",") + raw.count(b"[") + raw.count(b"{") > JSON_VALUES_MAX:
        raise ValueError
    body = json.loads(raw)
    if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
        raise ValueError
    if purpose == "agent":
        # На телефоне изображения разрешены только по отдельному маршруту зрения.
        pending = [body]
        while pending:
            part = pending.pop()
            if isinstance(part, dict):
                if part.get("type") in ("image", "document"):
                    raise PermissionError
                pending.extend(part.values())
            elif isinstance(part, list):
                pending.extend(part)
    return body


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
        rid = frame.get("id")
        if not isinstance(rid, str) or not ID.fullmatch(rid):
            return
        if frame.get("cancel") is True:
            self.discarding.pop(rid, None)
            if rid in self.pending:
                self.pending[rid].task.cancel()
            return
        chunk = frame.get("body")
        turn = frame.get("turn")
        if (not isinstance(chunk, str) or len(chunk) > PART_CHARS or not chunk.isascii()
                or not isinstance(turn, str) or not ID.fullmatch(turn)):
            raise ValueError
        size = len(chunk)
        complete = frame.get("more") is not True
        if rid in self.discarding:
            # Мост уже отправил остальные части. Не принимать хвост тела за новый запрос.
            previous, count = self.discarding.pop(rid)
            if previous != turn or count >= PARTS_MAX:
                raise ValueError
            if not complete:
                self.discarding[rid] = (turn, count + 1)
            return
        request = self.pending.get(rid)
        purpose = frame.get("purpose")
        if request and purpose != request.purpose:
            raise ValueError
        if request and (request.complete or request.turn != turn or request.parts >= PARTS_MAX):
            refusals += 1
            raise ValueError
        if (self.size + size > LINK_BUDGET or buffered + size > PROCESS_BUDGET
                or request is None and (len(self.pending) >= PENDING_MAX
                                        or sum(r.turn == turn for r in self.pending.values()) >= PER_TURN)):
            refusals += 1
            if request:
                request.task.cancel()
            if not complete:
                if len(self.discarding) >= PENDING_MAX:
                    raise ValueError
                self.discarding[rid] = (turn, request.parts + 1 if request else 1)
            reply = self.background(self._busy(rid))
            self.replies.add(reply)
            reply.add_done_callback(self.replies.discard)
            return
        if request is None:
            path, beta = frame.get("path"), frame.get("beta", "")
            if not isinstance(path, str) or len(path) > 64 or not isinstance(beta, str) or len(beta) > 2048:
                raise ValueError
            queue = asyncio.Queue(PARTS_MAX)
            task = self.background(self._request(rid, {"path": path, "turn": turn, "beta": beta,
                                                       "purpose": purpose}, queue))
            request = self.pending[rid] = Incoming(turn, queue, task, purpose)
            task.add_done_callback(lambda _: self._finished(rid))
        request.parts += 1
        request.size += size
        request.complete = complete
        self.size += size
        buffered += size
        request.queue.put_nowait((chunk, request.complete))

    async def _request(self, rid, first, queue):
        async def send(**fields):
            await self.link.send({"t": "studio_api", "id": rid, **fields})

        status = 400
        try:
            path, turn, beta = first.get("path"), first.get("turn"), first.get("beta", "")
            if (path not in PATHS or not isinstance(turn, str) or not ID.fullmatch(turn)
                    or not isinstance(beta, str) or not re.fullmatch(r"[a-zA-Z0-9.,_ -]{0,2048}", beta)):
                raise ValueError
            purpose = first.get("purpose")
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
            if purpose:
                if (config.model != initial.model or config.api_url != initial.api_url
                        or body.get("model") != config.model):
                    raise PermissionError
                body["model"] = config.model
            # Пользовательский выбор модели не даёт прав на другие модели этого ключа.
            if not body.get("model") or body["model"] != config.model and body["model"] not in config.aliases.values():
                body["model"] = config.model
            if path == "/v1/messages" and type(body.get("max_tokens")) is int:
                body["max_tokens"] = min(config.output, body["max_tokens"])
            headers = {"anthropic-version": "2023-06-01", "Content-Type": "application/json"}
            if beta:
                headers["anthropic-beta"] = beta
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
                            await send(data=base64.b64encode(block[start:start + 65536]).decode("ascii"))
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
