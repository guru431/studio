"""Локальный выключатель и один короткоживущий сеанс рабочего стола.

Протокол умеет читать выключатель, но не менять его. Системные объекты живут в одном
рабочем потоке; кадры не накапливаются, а потерявший связь зритель теряет ввод.
"""
import asyncio
import concurrent.futures
import secrets
import threading

from .errors import Refused
from . import host
from .native import core

LEASE_SEC = 10
OP_SEC = 5
CLIPBOARD_MAX = 65536
TEXT_MAX = 4096
EVENTS_MAX = 32
RESOLUTIONS = (640, 800, 1024, 1280, 1600, 1920, 2560)


def _keys():
    if host.MACOS:
        from .desktop_macos import KEYS
    elif host.LINUX:
        from .desktop_portal import KEYS
    else:
        from .desktop_native import KEYS
    return KEYS


def validate_events(events) -> list[dict]:
    return core.desktop_events(events, EVENTS_MAX, TEXT_MAX, _keys)


class Desktop:
    def __init__(self, enabled=False, *, factory=None, now=host.awake_clock()):
        self._enabled = enabled is True
        self.capable = host.MACOS or not host.LINUX
        self._factory = factory
        self._now = now
        self._guard = threading.RLock()
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="studio-desktop")
        self._native = None
        self._owner = self._control = None
        self._deadline = 0
        self._generation = 0
        self._pending = None
        self._serial = asyncio.Lock()
        self._requests = 0
        self._watchdog = None
        self._closed = False

    def authorize_local(self):
        """Linux system chooser. Called only by the local menu, never by a protocol op."""
        from .desktop_linux import NativeDesktop
        with self._guard:
            if self._closed or self._control is not None:
                raise Refused("busy", "Сначала завершите текущий сеанс рабочего стола")
            generation = self._generation
        backend = NativeDesktop()
        try:
            backend.authorize_local()
            with self._guard:
                if self._closed or generation != self._generation or self._control is not None:
                    raise Refused("gone", "Состояние моста изменилось")
                old, self._native = self._native, backend
                self._generation += 1
                self.capable = True
                if old is not None:
                    self._pool.submit(self._release, old)
        except BaseException:
            backend.release()
            raise

    def set_enabled(self, enabled: bool) -> None:
        """Только Controller из локального окна. Не является операцией протокола."""
        if type(enabled) is not bool:
            raise ValueError("desktop_enabled")
        with self._guard:
            if self._enabled == enabled and enabled:
                return
            self._enabled = enabled
            if not enabled:
                self.revoke()

    def revoke(self, session=None, control=None) -> None:
        with self._guard:
            if session is not None and self._owner != session:
                return
            if control is not None and self._control != control:
                return
            self._generation += 1
            self._owner = self._control = None
            self._deadline = 0
            native, self._native = self._native, None
            if not self._closed and native is not None:
                self._pool.submit(self._release, native)

    def disconnect(self):
        # A chooser grant waiting for its first viewer is local. An established remote lease ends.
        with self._guard:
            if self._control is not None:
                self.revoke()

    def _release(self, native):
        if native is not None:
            try:
                native.release()
            except Exception:
                pass  # выключатель уже закрыт; в журнал не попадают данные Windows

    def expire(self):
        with self._guard:
            if self._control is not None and self._now() >= self._deadline:
                self.revoke()

    def status(self) -> dict:
        with self._guard:
            self.expire()
            return {"enabled": self._enabled, "active": self._control is not None,
                    "resolutions": list(RESOLUTIONS)}

    def _check(self, session, control, generation):
        self.expire()
        if not self._enabled or self._closed:
            raise Refused("desktop_disabled", "Рабочий стол выключен. Включите его в окне моста на компьютере")
        if generation != self._generation:
            raise Refused("gone", "Сеанс рабочего стола завершён")
        if control is not None and (self._owner != session or self._control is None
                                    or not secrets.compare_digest(self._control, control)):
            raise Refused("owned", "Сеанс рабочего стола завершён или открыт в другом окне")

    async def _run(self, session, control, action):
        if self._requests >= 4:
            raise Refused("busy", "Рабочий стол занят — повторите действие")
        self._requests += 1
        try:
            async with self._serial:
                return await self._run_one(session, control, action)
        finally:
            self._requests -= 1

    async def _run_one(self, session, control, action):
        with self._guard:
            generation = self._generation
            self._check(session, control, generation)
            if self._pending is not None and not self._pending.done():
                raise Refused("busy", "Рабочий стол занят — повторите действие")

            def work():
                with self._guard:
                    self._check(session, control, generation)
                    if self._native is None:
                        if self._factory is None:
                            if host.MACOS:
                                from .desktop_macos import NativeDesktop
                            elif host.LINUX:
                                from .desktop_linux import NativeDesktop
                            else:
                                from .desktop_native import NativeDesktop
                            self._factory = NativeDesktop
                        self._native = self._factory()
                    native = self._native
                return action(native, generation)

            future = self._pending = self._pool.submit(work)
        try:
            wrapped = asyncio.wrap_future(future)
            wrapped.add_done_callback(lambda done: None if done.cancelled() else done.exception())
            result = await asyncio.wait_for(asyncio.shield(wrapped), OP_SEC)
        except asyncio.CancelledError:
            self.revoke(session, control)
            raise
        except TimeoutError:
            self.revoke(session, control)
            raise Refused("desktop_unavailable", "Компьютер не ответил — подключитесь к рабочему столу снова") from None
        except Refused as error:
            if error.code == "desktop_unavailable":
                self.revoke(session, control)
            raise
        with self._guard:
            self._check(session, control, generation)
            if control is not None:
                self._deadline = self._now() + LEASE_SEC
        return result

    async def start(self, session) -> dict:
        with self._guard:
            self.expire()
            self._check(session, None, self._generation)
            if self._control is not None:
                raise Refused("busy", "Рабочий стол уже открыт — завершите другой сеанс")
            # Занять место до первого await: две вкладки не получают один сеанс.
            self._owner, self._control = session, secrets.token_hex(16)
            control = self._control
            self._deadline = self._now() + LEASE_SEC
        try:
            monitors = await self._run(session, control, lambda native, _: native.monitors())
            if not monitors:
                raise Refused("unavailable", "Нет доступных мониторов")
        except BaseException:
            self.revoke(session, control)
            raise
        if self._watchdog is None or self._watchdog.done():
            self._watchdog = asyncio.create_task(self._watch())
        return {"control": control, "monitors": monitors,
                "monitor": next((m["id"] for m in monitors if m["primary"]), monitors[0]["id"])}

    async def _watch(self):
        while self.status()["active"]:
            await asyncio.sleep(1)
            self.expire()

    async def frame(self, session, control, monitor, max_edge=1600):
        if type(max_edge) is not int or not 640 <= max_edge <= 2560:
            raise Refused("invalid")
        return await self._run(session, control, lambda native, _: native.frame(monitor, max_edge=max_edge))

    async def input(self, session, control, events):
        validate_events(events)

        def send(native, generation):
            for event in events:
                with self._guard:
                    self._check(session, control, generation)
                    native.input([event])
            return {}

        return await self._run(session, control, send)

    async def clipboard(self, session, control, text):
        if text is not None and (not isinstance(text, str) or len(text) > CLIPBOARD_MAX or "\x00" in text):
            raise Refused("invalid")

        def transfer(native, generation):
            with self._guard:
                self._check(session, control, generation)
                value = native.clipboard(text)
                if not isinstance(value, str) or len(value) > CLIPBOARD_MAX:
                    raise Refused("too_large", "В буфере больше 65 536 знаков")
                return {"text": value}

        return await self._run(session, control, transfer)

    def stop(self, session, control):
        with self._guard:
            self._check(session, control, self._generation)
            self.revoke(session)
        return {}

    async def close(self):
        with self._guard:
            self.revoke()
            self._closed = True
        if self._watchdog is not None:
            self._watchdog.cancel()
            await asyncio.gather(self._watchdog, return_exceptions=True)
        await asyncio.get_running_loop().run_in_executor(None, self._pool.shutdown, True)
