"""Общие процессы чтения метаданных и ограниченные снимки в памяти моста."""
import asyncio
import logging
import time
from contextlib import asynccontextmanager

from . import limits
from .native import core

log = logging.getLogger(__name__)
RPC_IDLE_SEC = 120


async def project_sessions(page, *, rows_key, id_key, pattern, belongs):
    """Каталоги ACP и Codex могут вернуть общую страницу. Готовый список содержит до CHATS_MAX чатов проекта."""
    listing = core.ProjectSessions(id_key, limits.CHATS_MAX)
    cursor = None
    for _ in range(100):
        data = await page(cursor)
        cursor = data.get("nextCursor")
        complete = await asyncio.to_thread(listing.collect, data.get(rows_key), cursor, pattern, belongs)
        if complete is not None:
            return listing.items(), complete
    return listing.items(), False


class SharedRpc:
    """Один служебный процесс. Запрос и отключение по простою исключают друг друга."""

    def __init__(self, connect, *, keep_on=()):
        self._connect, self._keep_on = connect, keep_on
        self._lock = asyncio.Lock()
        self.client = self._idle = None

    def _cancel_idle(self):
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None

    @asynccontextmanager
    async def use(self, project):
        async with self._lock:
            self._cancel_idle()
            if self.client is None:
                self.client = await self._connect(project)
            try:
                yield self.client
            except BaseException as error:
                # Отказ живого сервера (например, not_found) не требует перезапуска.
                if not isinstance(error, self._keep_on) or error.transport:
                    await self._disconnect()
                raise
            finally:
                if self.client is not None:
                    self._idle = asyncio.create_task(self._expire())

    async def _disconnect(self):
        client, self.client = self.client, None
        if client is not None:
            await client.disconnect()

    async def _expire(self):
        await asyncio.sleep(RPC_IDLE_SEC)
        async with self._lock:
            self._idle = None
            try:
                await self._disconnect()
            except Exception as error:
                log.warning("Отключение по простою: %s", type(error).__name__)

    async def close(self):
        async with self._lock:
            self._cancel_idle()
            await self._disconnect()


class Cache:
    def __init__(self, *, now=time.monotonic, maximum=128):
        self.now = now
        self.snapshots = core.MetadataCache(maximum)
        self.pending = {}

    def peek(self, key):
        return self.snapshots.peek(key, self.now)

    def start(self, key, load, *, ttl):
        if key in self.pending:
            return self.pending[key]

        async def read():
            try:
                value = await load()
                if self.pending.get(key) is task:
                    self.snapshots.store(key, self.now() + ttl, value)
                return value
            finally:
                if self.pending.get(key) is task:
                    self.pending.pop(key, None)

        task = asyncio.create_task(read())
        self.pending[key] = task
        # Фоновая проверка GitHub может остаться без ожидающего HTTP-запроса.
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        return task

    async def get(self, key, load, *, ttl, refresh=False):
        if not refresh and (value := self.peek(key)) is not None:
            return value
        return await asyncio.shield(self.start(key, load, ttl=ttl))

    def invalidate(self, project=None):
        # Завершение уже начатого чтения не воскресит устаревший снимок.
        self.snapshots.invalidate(project, self.pending)


HistoryIndex = core.HistoryIndex
