"""Общие процессы чтения метаданных и ограниченные снимки в памяти моста."""
import asyncio
import json
import logging
import threading
import time
from collections import OrderedDict
from contextlib import asynccontextmanager

from . import limits

log = logging.getLogger(__name__)
RPC_IDLE_SEC = 120


async def project_sessions(page, *, rows_key, id_key, pattern, belongs):
    """Каталоги ACP и Codex могут вернуть общую страницу. Лимит относится к разным чатам проекта."""
    rows, cursors, cursor = {}, set(), None

    def collect(batch):
        for row in batch:
            target = row.get(id_key) if isinstance(row, dict) else None
            if not isinstance(target, str) or not pattern.fullmatch(target) or target in rows:
                continue
            if not belongs(row):
                continue
            if len(rows) == limits.CHATS_MAX:
                return False
            rows[target] = row
        return True

    for _ in range(100):
        data = await page(cursor)
        batch = data.get(rows_key)
        if not isinstance(batch, list) or not await asyncio.to_thread(collect, batch):
            break
        cursor = data.get("nextCursor")
        if not cursor:
            return list(rows.values()), True
        if len(rows) == limits.CHATS_MAX or not isinstance(cursor, str) or cursor in cursors:
            break
        cursors.add(cursor)
    return list(rows.values()), False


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
        self.now, self.maximum = now, maximum
        self.values = OrderedDict()
        self.pending = {}

    def peek(self, key):
        entry = self.values.get(key)
        if entry is None or entry[0] <= self.now():
            return None
        self.values.move_to_end(key)
        return entry[1]

    def start(self, key, load, *, ttl):
        if key in self.pending:
            return self.pending[key]

        async def read():
            try:
                value = await load()
                if self.pending.get(key) is task:
                    self.values[key] = (self.now() + ttl, value)
                    self.values.move_to_end(key)
                    while len(self.values) > self.maximum:
                        self.values.popitem(last=False)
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
        for key in set(self.values) | set(self.pending):
            if project is None or key[0] == project:
                self.values.pop(key, None)
                # Завершение уже начатого чтения не воскресит устаревший снимок.
                self.pending.pop(key, None)


class HistoryIndex:
    """Нормализованные истории только с проверенной ревизией источника и бюджетом памяти."""
    def __init__(self, maximum=12, budget=8 * 1024 * 1024):
        self.maximum, self.budget = maximum, budget
        self.values = OrderedDict()
        self.lock = threading.Lock()
        self.size = 0

    def get(self, key, revision):
        if revision is None:
            return None
        with self.lock:
            value = self.values.get(key)
            if value is None or value[0] != revision:
                return None
            self.values.move_to_end(key)
            return value[1]

    def put(self, key, before, after, items):
        if before is None or before != after:
            return
        size = len(json.dumps(items, ensure_ascii=True))
        if size > self.budget:
            return
        with self.lock:
            old = self.values.pop(key, None)
            self.size -= old[2] if old else 0
            self.values[key] = (after, items, size)
            self.size += size
            while len(self.values) > self.maximum or self.size > self.budget:
                _, value = self.values.popitem(last=False)
                self.size -= value[2]

    def clear(self):
        with self.lock:
            self.values.clear()
            self.size = 0
