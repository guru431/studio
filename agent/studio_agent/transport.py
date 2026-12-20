"""Неблокирующий TCP/TLS для WebSocket Rust. Один цикл asyncio обслуживает ввод, пинги и SDK."""
import asyncio
import contextlib
import ssl

from websockets.asyncio.client import connect as Client
from websockets.exceptions import ConnectionClosed
from websockets.frames import Close
from websockets.proxy import get_proxy
from websockets.uri import parse_uri

from .native import core


class ProxyClient(Client):
    """Прокси настраивается средствами ОС. С ключом устройства не следуем перенаправлениям."""

    def process_redirect(self, exc):
        return exc


async def connect(uri, **options):
    target = parse_uri(uri)
    if not hasattr(core, "Socket") or await asyncio.to_thread(get_proxy, target):
        return await ProxyClient(uri, **options)
    async with asyncio.timeout(options["open_timeout"]):
        tls = await asyncio.to_thread(ssl.create_default_context) if target.secure else None
        address = f"[{target.host}]" if ":" in target.host else target.host
        endpoint = f"{'wss' if tls else 'ws'}://{address}:{target.port}{target.resource_name}"
        socket = core.Socket(endpoint, options["additional_headers"]["Authorization"],
                             options["user_agent_header"], options["max_size"])
        reader, writer = await asyncio.open_connection(target.host, target.port, ssl=tls)
        stream = Stream(reader, writer, socket)
        try:
            await stream.flush()
            while not await stream.read():
                await stream.flush()
        except ConnectionClosed:
            writer.close()
            raise ConnectionError("Studio закрыла соединение до рукопожатия") from None
        except BaseException:
            writer.close()
            raise
        stream.heartbeat = asyncio.create_task(stream.keepalive(options["ping_interval"], options["ping_timeout"]))
        return stream


class Stream:
    def __init__(self, reader, writer, socket):
        self.reader = reader
        self.writer = writer
        self.socket = socket
        self.token = 0
        self.pong = asyncio.Event()
        self.closed = False

    async def keepalive(self, interval, timeout):
        try:
            while True:
                await asyncio.sleep(interval)
                self.token += 1
                self.pong.clear()
                async with asyncio.timeout(timeout):
                    self.socket.ping(self.token)
                    await self.flush()
                    await self.pong.wait()
        except OSError:
            self.writer.transport.abort()

    async def flush(self):
        if data := self.socket.output():
            self.writer.write(data)
            await self.writer.drain()

    async def read(self):
        data = await self.reader.read(128 * 1024)
        if not data:
            raise ConnectionClosed(None, None)
        return self.socket.feed(data)

    async def recv(self):
        try:
            while True:
                text, code, pong = self.socket.next()
                if code is not None:
                    self.closed = True
                    with contextlib.suppress(OSError):
                        await self.flush()
                    raise ConnectionClosed(Close(code, ""), None)
                await self.flush()
                if pong is not None:
                    if pong == self.token:
                        self.pong.set()
                    continue
                if text is not None:
                    return text
                await self.read()
        except OSError:
            raise ConnectionClosed(None, None) from None

    async def send(self, text):
        try:
            self.socket.send(text)
            await self.flush()
        except OSError:
            self.writer.transport.abort()
            raise ConnectionClosed(None, None) from None

    async def close(self, code=1000):
        self.heartbeat.cancel()
        await asyncio.gather(self.heartbeat, return_exceptions=True)
        try:
            async with asyncio.timeout(2):
                if not self.closed and not self.writer.is_closing():
                    self.closed = True
                    self.socket.close(code)
                    await self.flush()
                self.writer.close()
                await self.writer.wait_closed()
        except OSError:
            self.writer.transport.abort()
