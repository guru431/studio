"""Общая основа помощников ACP по stdio (OpenCode, DeepSeek Harness): процесс, сессии, поток и карточки студии.

Только локальный процесс, без TCP и журналирования содержимого. Движок задаёт атрибуты класса и точки расширения
`AcpRunner`; то, что есть только у одного движка (дети, fork, нативный API), живёт в его модуле."""

import asyncio
import contextlib
import json
import logging
import re
import secrets
import threading
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path

from . import VERSION, events, history_images, host, jobs, limits, metadata, store
from .native import core
from .codex import same_project
from .errors import Refused
from .turns import Runner, _Ask

log = logging.getLogger(__name__)
RPC_SEC = 60
MODEL_ID = re.compile(r"[A-Za-z0-9._:\[\]/@+\-]{1,300}")
EFFORT_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")


class RpcError(Exception):
    """Тело ошибки может содержать пути/тексты; в исключении только метод и код.

    `transport` — канал с ACP оборвался; без него — ответ живого процесса. `owned` — сессию держит другой процесс
    (DeepSeek Harness: `data.details` «already owned by an active write handle»); `image` — отказ параметров из-за
    картинки в prompt. Из тела ошибки остаются только эти признаки."""

    def __init__(self, *, method=None, code=None, not_found=False, transport=False, owned=False, image=False, auth=False):
        super().__init__()
        self.method, self.code, self.not_found = method, code if type(code) is int else None, not_found
        self.transport, self.owned, self.image = transport, owned, image
        self.auth = auth

    @classmethod
    def of(cls, method, error):
        """Ошибка JSON-RPC `error` ответа на `method`: признаки без текста."""
        return cls(method=method, **core.acp_error(error))


INSPECT = object()  # omitted access means metadata only, even when a turn uses default permissions


class Client:
    tracks_delivery = True
    capabilities = {"elicitation": {"form": True}}
    """ACP JSON-RPC с процессом `command` (целиком: программа и аргументы); `env` — окружение процесса или наследуемое."""

    def __init__(self, command: Sequence[str], cwd: Path, *, env: Mapping[str, str] | None = None,
                 spawn=asyncio.create_subprocess_exec):
        self.command, self.cwd, self.env, self.spawn = [str(part) for part in command], cwd, env, spawn
        self.process = self.reader = self.job = None
        self.pending, self.methods = {}, {}
        self.inbox = asyncio.Queue()
        self.seq = 0
        self.info = {}

    async def _start(self):
        self.process = await self.spawn(*self.command, cwd=str(self.cwd),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            limit=limits.FRAME_MAX, creationflags=host.NO_WINDOW,
            **({"env": dict(self.env)} if self.env is not None else {}), **host.process_group())
        # MCP-серверы и шеллы CLI — в его job: disconnect не оставит их сиротами.
        self.job = jobs.attach(getattr(self.process, "pid", None))
        self.reader = asyncio.create_task(self._read())

    async def connect(self):
        await self._start()
        try:
            self.info = await self.request("initialize", {"protocolVersion": 1,
                "clientInfo": {"name": "studio-agent", "version": VERSION},
                "clientCapabilities": self.capabilities})
        except BaseException:
            await self.disconnect()
            raise

    async def send(self, frame):
        await self._write({"jsonrpc": "2.0", **frame})

    async def _write(self, frame):
        self.process.stdin.write((json.dumps(frame, ensure_ascii=True, allow_nan=False) + "\n").encode())
        try:
            await self.process.stdin.drain()
        except BaseException as error:
            error.written = True
            raise

    async def request(self, method, params, *, timeout=RPC_SEC, delivered=None):
        self.seq += 1
        rid = self.seq
        future = asyncio.get_running_loop().create_future()
        self.pending[rid], self.methods[rid] = future, method
        try:
            try:
                await self.send({"id": rid, "method": method, "params": params})
            except BaseException as error:
                if delivered is not None and not delivered.done():
                    delivered.set_result("unknown" if getattr(error, "written", False) else "failed")
                raise
            if delivered is not None and not delivered.done():
                delivered.set_result("sent")
            if timeout is None:
                return await future
            return await asyncio.wait_for(future, timeout)
        finally:
            self.pending.pop(rid, None)
            self.methods.pop(rid, None)

    async def _read(self):
        try:
            while line := await self.process.stdout.readline():
                frame = json.loads(line)
                if not isinstance(frame, dict):
                    raise RpcError()
                core.rpc_dispatch(self, frame, RpcError, False)
        except (ValueError, OSError, RpcError, TypeError, AttributeError):
            pass
        finally:
            core.rpc_eof(self, RpcError)

    async def disconnect(self):
        if self.process is not None:
            if self.process.stdin is not None:
                self.process.stdin.close()
            try:
                await asyncio.wait_for(self.process.wait(), 3)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    self.process.kill()
                await self.process.wait()
        if self.job is not None:
            self.job.close()  # оставшиеся потомки CLI завершаются вместе с job
            self.job = None
        if self.reader is not None:
            self.reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.reader
        self.process = self.reader = None


class Aliases:
    """UUID студии → ID сессии и её метаданные. Переписка остаётся в хранилище CLI."""

    def __init__(self, home: Path, filename: str, session_id: re.Pattern):
        self.path = home / filename
        self.session_id = session_id
        self.lock = threading.Lock()

    def load(self):
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict):
            raise ValueError(self.path.stem)
        return data

    def target(self, project, chat):
        item = self.load().get(chat)
        if item is None:
            return None
        target = item.get("session") if isinstance(item, dict) else None
        if not (isinstance(target, str) and self.session_id.fullmatch(target)
                and same_project(item.get("project"), project)):
            raise Refused("not_found")
        return target

    def put(self, project, chat, target):
        self.merge({chat: {"project": str(project.resolve()), "session": target, "studio": True}})

    def merge(self, values):
        with self.lock:
            data = self.load()
            data.update(values)
            store.write_atomic(self.path, json.dumps(data, ensure_ascii=True).encode())

    def rename(self, project, chat, title):
        with self.lock:
            data = self.load()
            item = data.get(chat)
            if not isinstance(item, dict) or not same_project(item.get("project"), project):
                raise Refused("not_found")
            item["title"] = title
            store.write_atomic(self.path, json.dumps(data, ensure_ascii=True).encode())


options = core.acp_options
values = core.acp_values
settings = core.acp_settings
text_of = core.acp_text
_assistant_chunk = core.acp_chunk
step_of = core.acp_step
normalize = core.acp_history


def timestamp(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError, AttributeError):
        return None


usage = core.acp_usage
context = core.acp_context


def drain(rpc, target, child=None, known=None):
    """Накопленные `session/update` сессии `target` из входящей очереди. `child(update, target, known)` отделяет
    дочерние сессии: None — родитель, False — метка без доказанной цепочки (отбрасывается), словарь — ребёнок."""
    return core.acp_drain(rpc, target, child, known)


class TurnClient:
    def __init__(self, rpc):
        self.rpc, self.session = rpc, None

    async def interrupt(self):
        if self.session is not None:
            await self.rpc.send({"method": "session/cancel", "params": {"sessionId": self.session}})

    async def disconnect(self):
        await self.rpc.disconnect()


class AcpRunner(Runner):
    """Ходы помощника ACP. Подкласс задаёт атрибуты класса и `_connect`, `_open`, `_discard`, `_history_items`;
    если он сообщает детей (`_child_of` не None), то и `_child(t, child)`."""

    def start(self, project, pid, chat, text, model, effort, *, agent_mode=None, additional_directories=None, **kwargs):
        result = super().start(project, pid, chat, text, model, effort, **kwargs)
        self._turns[chat].opencode_options = {'agent_mode': agent_mode, 'additional_directories': additional_directories}
        return result

    ENGINE: str
    LABEL: str  # имя помощника в журнале и запасной версии
    SESSION_ID: re.Pattern
    EFFORT_KEY = "effort"  # id опции усилия в `configOptions`
    SELECT_MODE = True
    MODEL_ID = MODEL_ID  # допустимые значения модели в каталоге
    ALIASES_FILE: str  # файл соответствий UUID студии → сессия в каталоге моста
    CHOICES_DIR: str  # каталог настроек чатов (`store.Choices`)
    NAMESPACE: uuid.UUID  # UUID студии для сессий, созданных вне студии
    FAILED: str  # слова сбоя хода
    UNAVAILABLE: str  # слова отказа: выбранные модель, усилие или режим недоступны

    def __init__(self, emit, *, home: Path, choices=None, find_cli=None, factory=None):
        (home / self.CHOICES_DIR).mkdir(parents=True, exist_ok=True)
        super().__init__(emit, choices=choices or store.Choices(home / self.CHOICES_DIR), cli_path=None)
        self.find_acp = find_cli
        self.rpc_factory = factory
        self.aliases = Aliases(home, self.ALIASES_FILE, self.SESSION_ID)
        self.catalog = None
        self.models, self.efforts, self.version = [], [], ""
        self._catalog_rpc = metadata.SharedRpc(self._connect, keep_on=RpcError)
        self._probe_lock = asyncio.Lock()
        self._histories = metadata.HistoryIndex()  # история по ревизии строки `session/list`: страницы и поиск

    # --- точки расширения ---

    async def _connect(self, project, *, access=None):
        """Запущенный и инициализированный `Client` в папке проекта; `access` — права чата хода."""
        raise NotImplementedError

    async def _mcp(self, rpc, project):
        return []

    def _features(self, rpc, state):
        return []

    async def _new(self, rpc, project, directories=None):
        return await rpc.request("session/new", {"cwd": str(project), "mcpServers": await self._mcp(rpc, project),
            **({'additionalDirectories': directories} if directories is not None else {})})

    async def _open(self, rpc, project, target, directories=None):
        """Существующая сессия в этом процессе; ответ — состояние `configOptions` (и `_studio_directories`)."""
        raise NotImplementedError

    async def _discard(self, rpc, target):
        """Удалить или закрыть пустую сессию, которую создал этот вызов; пользовательские сессии не трогает."""
        raise NotImplementedError

    async def _history_items(self, project, target, row, *, image_blocks=None):
        """Сообщения сессии (как `normalize`); `row` — строка `session/list` или None."""
        raise NotImplementedError

    def _child_of(self, update, target, known):
        return None

    def _progress(self, t, update):
        pass

    def _extension(self, t, method, params):
        pass

    def _background(self, t):
        """Ожидание автоматического продолжения после ответа на session/prompt, если оно есть."""
        return None

    def _settings(self, t, data):
        """Настройки хода для события `settings` из состояния `configOptions`."""
        return self._session_settings(data, t.access)

    def _session_settings(self, data, access=None):
        current = settings(data, access, effort_key=self.EFFORT_KEY)
        if not self.SELECT_MODE:
            current.pop("agent_mode", None)
            current.pop("modes", None)
        return current

    def _failure(self, t, error):
        """Слова сбоя хода: отказ — его слова, остальное — `FAILED`."""
        return error.message if isinstance(error, Refused) else self.FAILED

    def _prompt_failure(self, result, text):
        return None

    async def _resume_turn(self, rpc, project, target, directories):
        return await self._open(rpc, project, target, directories)

    def _remember_history(self, t, replay):
        pass

    # --- общее ---

    async def _steer_input(self, t, text, images, message_id):
        return self._queue_input(t, text, images, message_id)

    def _updates(self, rpc, target, *, children=None):
        return drain(rpc, target, self._child_of, children)

    async def probe(self, root):
        async with self._probe_lock:
            return await self._probe(root)

    async def _probe(self, root):
        rpc, temporary, ready, catalog = None, None, False, None
        try:
            rpc = await self._connect(root)
            self.version = str(rpc.info.get("agentInfo", {}).get("version") or self.LABEL)[:64]
            data = await self._new(rpc, root)
            temporary = data["sessionId"]
            models = core.acp_models(data, self.MODEL_ID)
            efforts = core.acp_efforts(data, self.EFFORT_KEY, EFFORT_ID)
            native = self._session_settings(data)
            for model in models:
                if model["id"] == native["model"]:
                    continue
                changed = await rpc.request("session/set_config_option", {
                    "sessionId": temporary, "configId": "model", "value": model["id"]})
                efforts.update(core.acp_efforts(changed, self.EFFORT_KEY, EFFORT_ID))
            catalog = {"version": self.version, "models": models, "efforts": sorted(efforts)[:100], "defaults": native}
            if features := self._features(rpc, data):
                catalog["features"] = features
            ready = bool(models)
        except Exception as e:
            log.warning("%s: каталог: %s", self.LABEL, type(e).__name__)
        finally:
            if rpc is not None:
                try:
                    if temporary is not None:
                        await asyncio.wait_for(self._discard(rpc, temporary), 5)
                except Exception as e:
                    ready = False
                    log.warning("%s: закрытие пробы: %s", self.LABEL, type(e).__name__)
                finally:
                    with contextlib.suppress(Exception):
                        await rpc.disconnect()
        if ready:
            self.catalog = catalog
            self.models, self.efforts = catalog["models"], catalog["efforts"]
        return ready

    async def chats(self, project):
        return (await self.chat_listing(project))[0]

    def _session_project(self, row, project):
        return same_project(row.get("cwd"), project)

    async def _session_rows(self, project):
        async with self._catalog_rpc.use(project) as rpc:
            async def page(cursor):
                return await rpc.request("session/list", {"cwd": str(project), **({"cursor": cursor} if cursor else {})})

            return await metadata.project_sessions(
                page, rows_key="sessions", id_key="sessionId", pattern=self.SESSION_ID,
                belongs=lambda row: self._session_project(row, project))

    async def chat_listing(self, project):
        if self.catalog is None:
            return [], False
        rows, complete = await self._session_rows(project)
        saved = await asyncio.to_thread(self.aliases.load)
        items, added = core.acp_listing(self, rows, saved, project, same_project)
        if added:
            await asyncio.to_thread(self.aliases.merge, added)
        return items, complete

    async def close(self, final=False, hold=False):
        await super().close(final=final, hold=hold)
        self._histories.clear()
        await self._catalog_rpc.close()

    @staticmethod
    def _revision(row):
        value = row.get('updatedAt') if row is not None else None
        return value if isinstance(value, (str, int)) and not isinstance(value, bool) else None

    async def _row(self, project, target):
        """Строка `session/list` сессии через общий процесс каталога (как `chats`): ревизия `updatedAt` и каталоги
        без запуска процесса ACP на каждое чтение; не нашлась или сбой — None (чтение идёт прежним путём)."""
        try:
            async with self._catalog_rpc.use(project) as rpc:
                cursor, seen = None, set()
                for _ in range(100):
                    page = await rpc.request(
                        'session/list', {'cwd': str(project), **({'cursor': cursor} if cursor else {})})
                    row = next((row for row in page.get('sessions', []) if row.get('sessionId') == target
                                and self._session_project(row, project)), None)
                    if row is not None:
                        return row
                    cursor = page.get('nextCursor')
                    if not cursor or cursor in seen:
                        return None
                    seen.add(cursor)
        except Exception as e:
            log.info("%s: ревизия истории: %s", self.LABEL, type(e).__name__)
        return None

    async def history(self, project, chat, before, limit):
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        if target is None:
            raise Refused("not_found", "нет такого чата")
        # Чтение всей сессии — отдельный процесс; его итог живёт до смены ревизии (`metadata.HistoryIndex`), так что
        # «более ранние» страницы и поиск по чатам не запускают процесс ACP заново. Идущий здесь ход — без кэша.
        key = (str(Path(project).resolve()), target)
        row = await self._row(project, target)
        before_revision = None if chat in self.live() else self._revision(row)
        items = self._histories.get(key, before_revision)
        if items is None:
            items = await self._history_items(project, target, row)
            if before_revision is not None:
                self._histories.put(key, before_revision, self._revision(await self._row(project, target)), items)
        return await asyncio.to_thread(core.provider_page, items, before, limit, self.ENGINE)

    async def history_image(self, project, chat, message_id, index):
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        if target is None:
            raise Refused("not_found", "нет такого чата")
        blocks = {}
        await self._history_items(project, target, None, image_blocks=blocks)
        return await asyncio.to_thread(history_images.payload, blocks.get(message_id), index, self.ENGINE, project)

    async def _configure(self, rpc, target, data, model, effort, agent_mode=None):
        for key, value in (("model", model), (self.EFFORT_KEY, effort), ('mode', agent_mode)):
            params = core.acp_configure(data, target, key, value, self.UNAVAILABLE)
            if params is not None:
                data = await rpc.request("session/set_config_option", params)
        return data

    async def state(self, project, chat, model=None, effort=None, access=None, *, agent_mode=None, additional_directories=None):
        saved = await asyncio.to_thread(self.choices.details, chat)
        model, effort, access, agent_mode, directories = core.acp_choices(
            saved, model, effort, access, agent_mode, additional_directories, self.SELECT_MODE)
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        rpc, temporary = await self._connect(project), None
        current = saved.get("context")
        commands = saved.get('commands', [])
        try:
            if target is not None:
                data = await self._open(rpc, project, target)
                if directories is None:
                    directories = data.get('_studio_directories')
                commands, current = core.acp_replay(self._updates(rpc, target), commands, current, True)
            else:
                data = await self._new(rpc, project, directories)
                temporary = data["sessionId"]
            if model or effort or agent_mode or additional_directories is not None:
                if temporary is None:
                    # Предпросмотр выбора не меняет существующую сессию CLI.
                    previous = self._session_settings(data)
                    data = await self._new(rpc, project, directories)
                    temporary = data["sessionId"]
                    model, effort = model or previous["model"], effort or previous["effort"]
                    agent_mode = agent_mode or previous.get('agent_mode')
                data = await self._configure(rpc, temporary, data, model, effort, agent_mode)
            commands, _ = core.acp_replay(self._updates(rpc, temporary or target), commands, None, False)
            return {"settings": {**self._session_settings(data, access), 'commands': commands,
                    'additional_directories': directories or []}, "context": current}
        finally:
            try:
                if temporary is not None:
                    await self._discard(rpc, temporary)
            finally:
                await rpc.disconnect()

    async def _prompt(self, t, params, **options):
        return await t.client.rpc.request("session/prompt", params, timeout=None, **options)

    def _record_usage(self, t, spent):
        self._add_turn_tokens(t, spent)
        t.context = core.acp_record_usage(t.context, spent)
        self._send(t, {"k": "context", **t.context})

    async def _run(self, t, text, model, effort, images):
        failure, cancelled, requests, prompt = None, False, set(), None
        try:
            text = await self._attachment_text(t, text, t.attachments)
            t.attachments = []
            saved = await asyncio.to_thread(self.choices.details, t.chat)
            extra = getattr(t, 'opencode_options', {})
            model, effort, t.access, agent_mode, directories = core.acp_choices(
                saved, model, effort, t.access, extra.get("agent_mode"), extra.get("additional_directories"),
                self.SELECT_MODE)
            t.context = saved.get("context")
            t.policy.check(t.access, directories)
            rpc = await self._connect(t.project, access=t.access)
            rpc.studio_policy = t.policy
            client = t.client = TurnClient(rpc)
            target = await asyncio.to_thread(self.aliases.target, t.project, t.chat)
            if t.stopped or t.closing:
                return
            resuming = target is not None
            if target is None:
                data = await self._new(rpc, t.project, directories)
                target = data["sessionId"]
                if not isinstance(target, str) or not self.SESSION_ID.fullmatch(target):
                    raise Refused("invalid")
                await asyncio.to_thread(self.aliases.put, t.project, t.chat, target)
            else:
                data = await self._resume_turn(rpc, t.project, target, directories)
                if directories is None:
                    directories = data.get('_studio_directories')
            t.policy.owner_only = self.ENGINE == "antigravity" and resuming and directories is None and not t.policy.shared
            t.policy.check(t.access, directories)
            client.session = target
            client.new_session = not resuming
            replay = self._updates(rpc, target)
            self._remember_history(t, replay)
            command_list, _ = core.acp_replay(replay, [], None, False)
            data = await self._configure(rpc, target, data, model, effort, agent_mode)
            t.settings = {**self._settings(t, data), 'commands': command_list}
            self._send(t, {"k": "settings", **t.settings})
            await asyncio.to_thread(self.choices.update, t.chat, model=model, effort=effort, access=t.access,
                                    agent_mode=t.settings.get('agent_mode'), additional_directories=directories,
                                    commands=command_list)
            if t.stopped or t.closing:
                return
            self._activity(t, "thinking")
            response_start = len(t.feed.text)
            params = core.acp_prompt(target, text, images)
            t.start_attempted = True
            prompt = asyncio.create_task(self._prompt(t, params))
            self._accepted(t)
            marker, settled = object(), object()
            prompt.add_done_callback(lambda _: rpc.inbox.put_nowait(marker))
            while True:
                frame = await rpc.inbox.get()
                if frame is marker:
                    result = await prompt
                    spent = usage(result.get('usage'))
                    if spent:
                        self._record_usage(t, spent)
                    self._status(t, {'retry': None})
                    if result.get("stopReason") == "cancelled":
                        t.stopped = True
                    elif not t.stopped:
                        failure = self._prompt_failure(result, t.feed.text[response_start:])
                        if failure:
                            break
                elif frame is settled:
                    await prompt
                if frame is marker or frame is settled:
                    # До очереди продолжаем читать поток, в том числе вопросы и разрешения детей.
                    if not (t.stopped or t.closing) and (wait := self._background(t)) is not None:
                        prompt = asyncio.create_task(wait)
                        prompt.add_done_callback(lambda _: rpc.inbox.put_nowait(settled))
                        continue
                    async with self._next_queue_input(t):
                        if not t.queued or t.stopped or t.closing or t.queue_expired:
                            t.finishing = True
                            break
                        message_id, extra_text, extra_images = t.queued[0]
                        response_start = len(t.feed.text)
                        params = core.acp_prompt(target, extra_text, extra_images)
                        delivered = asyncio.get_running_loop().create_future()
                        options = {"delivered": delivered} if getattr(rpc, "tracks_delivery", False) else {}
                        prompt = asyncio.create_task(self._prompt(t, params, **options))
                        prompt.add_done_callback(lambda _: rpc.inbox.put_nowait(marker))
                        if options:
                            await asyncio.wait((prompt, delivered), return_when=asyncio.FIRST_COMPLETED)
                            status = delivered.result() if delivered.done() else "failed"
                            if status == "unknown":
                                t.queue_meta[message_id]["uncertain"] = True
                            if status != "sent":
                                await prompt
                                raise RpcError()
                        else:
                            await asyncio.sleep(0)
                            if prompt.done():
                                prompt.result()
                        self._queued_sent(t, message_id)
                    continue
                if frame is None:
                    raise RpcError()
                if core.acp_route(self, t, frame, target):
                    task = asyncio.create_task(self._request(t, frame))
                    requests.add(task)
                    task.add_done_callback(requests.discard)
        except asyncio.CancelledError:
            cancelled = True
        except Refused as e:
            failure = self._failure(t, e)
        except Exception as e:
            log.warning("ход %s: %s: %s", t.turn, self.LABEL, type(e).__name__)
            failure = self._failure(t, e)
        finally:
            if prompt is not None:
                if not prompt.done():
                    prompt.cancel()
                await asyncio.gather(prompt, return_exceptions=True)
            t.finishing = True
            self._deny_all(t)
            if requests:
                for task in requests:
                    task.cancel()
                await asyncio.gather(*requests, return_exceptions=True)
            await self._finish(t, False, failure)
        if cancelled:
            raise asyncio.CancelledError

    def _notification(self, t, update):
        core.acp_notification(self, t, update)

    def _status(self, t, data):
        if data:
            t.progress[self.ENGINE] = {**t.progress.get(self.ENGINE, {}), **data}
            self._send(t, {'k': 'progress', **t.progress})

    async def _request(self, t, frame):
        try:
            await self._request_card(t, frame)
        except Exception as e:
            log.warning("ход %s: запрос %s: %s", t.turn, self.LABEL, type(e).__name__)
            with contextlib.suppress(Exception):
                await t.client.rpc.send({"id": frame["id"], "error": {"code": -32603, "message": "Request failed"}})

    async def _request_card(self, t, frame):
        method, p = frame["method"], frame.get("params", {})
        session = p.get("sessionId")
        # Чужая сессия — отказ; дочерняя сессия этого хода — карточка с её именем, ответ тем же id.
        if not frame.get("family", True) or session != t.client.session and (
                not isinstance(session, str) or session not in t.subtasks):
            await t.client.rpc.send({"id": frame["id"], "error": {"code": -32601, "message": "Unsupported request"}})
            return
        child = frame.get('child') or (session if session != t.client.session else None)
        subtask = (t.subtasks.get(child) or "без имени") if child else None
        rid = secrets.token_hex(8)
        if method == "session/request_permission":
            offered = p.get("options", [])
            if t.access == "auto" and (once := next((o for o in offered if o.get("kind") == "allow_once"), None)):
                await t.client.rpc.send({"id": frame["id"], "result": {"outcome": {
                    "outcome": "selected", "optionId": once["optionId"]}}})
                return
            tool = p.get("toolCall", {})
            always = any(o.get("kind") == "allow_always" for o in offered)
            event = events.ask_event(rid, tool.get("title", self.LABEL), tool.get("rawInput") or tool, always)
        elif method == "elicitation/create" and p.get("mode") == "form":
            questions, fields = core.acp_form(p)
            if not questions:
                await t.client.rpc.send({"id": frame["id"], "result": {"action": "cancel"}})
                return
            event = events.bound({"k": "ask", "request_id": rid, "kind": "question", "questions": questions})
            frame = {**frame, "_fields": fields}
        else:
            await t.client.rpc.send({"id": frame["id"], "error": {"code": -32601, "message": "Unsupported request"}})
            return
        if subtask:
            event["subtask"] = subtask
        ask = _Ask(event, asyncio.get_running_loop().create_future(), {"frame": frame}, [])
        t.asks[rid] = ask
        self._send(t, event)
        self._activity(t, "waiting")
        try:
            result = await ask.future
            if result is not None:
                await t.client.rpc.send({"id": frame["id"], "result": result})
        finally:
            if t.asks.get(rid) is ask:
                del t.asks[rid]
                self._send(t, {"k": "asked", "request_id": rid})

    def answer(self, pid, chat, request_id, decision, message, answers):
        if decision not in ("allow", "always", "deny"):
            raise Refused("invalid")
        t = self._turn(pid, chat)
        ask = t.asks.get(request_id) if t is not None else None
        if ask is None:
            raise Refused("gone")
        result = core.acp_answer(ask.data["frame"], ask.event, decision, answers)
        self._settle(t, request_id, result)

    def _deny_all(self, t):
        for rid, ask in list(t.asks.items()):
            result = {"action": "cancel"} if ask.event["kind"] == "question" else {"outcome": {"outcome": "cancelled"}}
            self._settle(t, rid, result)
