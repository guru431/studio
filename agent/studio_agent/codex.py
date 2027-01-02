"""Codex в мосте: каталог app-server, история и ходы с теми же карточками и снимками, что у Claude Code."""

import asyncio
import contextlib
import json
import logging
import os
import secrets
import threading
import time
import uuid
from pathlib import Path

from . import codex_progress, codex_rpc, events, history_images, host, limits, mcp, metadata, permissions, sessions, store, task_metrics
from .native import core
from .errors import Refused
from .turns import Runner, _Ask

log = logging.getLogger(__name__)
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent")
SCAN_EVERY_SEC = 600  # полный обход сессий проекта для сверки готового индекса — не чаще
CHILDREN_CACHE_SEC = 10
CHILDREN_CACHE_MAX = 32
# `step_update` вывода одного шага — не чаще: каждый несёт весь хвост до `limits.CLIP`, а очередь канала общая
# с ответами просьб. Первая дельта уходит сразу, следующие — одним последним состоянием в конце паузы.
STEP_UPDATE_SEC = 0.25


def _path_key(resolved: Path) -> str:
    path = str(resolved)
    return path if host.LINUX else path.casefold()


def same_project(left, right) -> bool:
    if not isinstance(left, str) or not Path(left).is_absolute():
        return False
    try:
        source, project = Path(left).resolve(), Path(right).resolve()
        if _path_key(source) == _path_key(project):
            return True
        # В старой записи Windows путь может сохранить префикс \\?\ даже после resolve().
        return os.name == "nt" and source.drive.startswith("\\\\?\\") and source.samefile(project)
    except (OSError, ValueError):
        return False


def last_context(path, home=None):
    """Последний счётчик CLI у сессии, открытой ещё до запуска моста; тексты не возвращаются."""
    if not isinstance(path, str):
        return None
    root = Path(home or os.environ.get("CODEX_HOME", Path.home() / ".codex")).resolve()
    try:
        target = Path(path).resolve()
        if not target.is_relative_to(root):
            return None
        with target.open("rb") as source:
            source.seek(0, 2)
            source.seek(max(0, source.tell() - 512 * 1024))
            lines = source.read().splitlines()
        return core.codex_rollout(lines)
    except OSError:
        pass
    return None


class Aliases:
    """UUID студии → UUID Codex и настоящий проект. Здесь только идентификаторы, без текстов чатов."""

    def __init__(self, home: Path):
        self.path = home / "codex-chats.json"
        self.lock = threading.Lock()

    def load(self):
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict):
            raise ValueError("codex-chats")
        return data

    def target(self, project, chat):
        item = self.load().get(chat)
        if item is None:
            return chat
        if not isinstance(item, dict) or not same_project(item.get("project"), project):
            raise Refused("not_found")
        thread = item.get("thread")
        if not isinstance(thread, str) or not limits.CHAT_ID.fullmatch(thread):
            raise Refused("not_found")
        return thread

    def put(self, project, chat, thread):
        with self.lock:
            data = self.load()
            data[chat] = {"project": str(project.resolve()), "thread": thread}
            store.write_atomic(self.path, json.dumps(data, ensure_ascii=True).encode())


web_search = core.codex_search
step_of = core.codex_step
spawned = core.codex_spawned
normalize = core.codex_history
editable_prompt = core.codex_editable_prompt


class _TurnClient:
    def __init__(self, rpc):
        self.rpc = rpc
        self.thread = self.turn = None
        self.accounted_tokens = {}

    async def interrupt(self):
        if self.turn is not None:
            await self.rpc.request("turn/interrupt", {"threadId": self.thread, "turnId": self.turn})

    async def disconnect(self):
        await self.rpc.disconnect()


class CodexRunner(Runner):
    def __init__(self, emit, *, home, choices=None, find_cli=None, factory=codex_rpc.Client, now=time.time):
        self.find_codex = find_cli or codex_rpc.find_cli
        super().__init__(emit, choices=choices or store.Choices(home), cli_path=None)
        self.aliases = Aliases(home)
        self.rpc_factory = factory
        self.now = now
        self.monotonic, self.sleep = time.monotonic, asyncio.sleep  # схлопывание вывода шага; тесты подменяют
        self.catalog = None
        self.models, self.efforts, self.version = [], [], ""
        self.default_efforts = {}
        self._meta = metadata.SharedRpc(self._connect_meta, keep_on=codex_rpc.RpcError)
        self._listing_meta = metadata.SharedRpc(self._connect_meta, keep_on=codex_rpc.RpcError)
        self._catalog_lock = asyncio.Lock()
        self._usage_meta = metadata.SharedRpc(self._connect_meta)
        self._histories = metadata.HistoryIndex()
        self._history_paths = {}
        self._children_cache = {}
        self._children_lock = asyncio.Lock()
        # Сверка готового индекса сессий полным обходом: задачи, сессии вне индекса, ID из индекса.
        self._scans, self._full, self._indexed, self._scanned = {}, {}, {}, {}

    async def takeover(self, project, pid, chat, owner, *, fork=False):
        if self._turn(pid, chat) is not None:
            return self.claim(pid, chat, owner)
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        path = await asyncio.to_thread(self.find_codex)
        if path is None:
            raise Refused("unsupported")
        rpc, opened = self.rpc_factory(path, project), None
        try:
            await rpc.connect()
            try:
                data = await rpc.request("thread/read", {"threadId": target})
            except codex_rpc.RpcError as e:
                if e.not_found:
                    return {"available": True}
                raise
            if not same_project(data.get("thread", {}).get("cwd"), project):
                raise Refused("not_found")
            # Нужны только id и cwd; история целиком одной строкой бывает в сотни МиБ (`excludeTurns`).
            data = await rpc.request("thread/fork" if fork else "thread/resume", {"threadId": target, "excludeTurns": True})
            opened = data.get("thread", {}).get("id")
            if not isinstance(opened, str) or not limits.CHAT_ID.fullmatch(opened) or not same_project(
                    data.get("thread", {}).get("cwd"), project) or (fork and opened == target):
                raise Refused("invalid")
            if fork:
                await asyncio.to_thread(self.aliases.put, project, chat, opened)
            return {"available": True, "forked": fork}
        except codex_rpc.RpcError as e:
            if e.writer_active:
                return {"available": False, "external": True}
            raise Refused("conflict", "Не удалось проверить сессию Codex — повторите позже") from None
        finally:
            if opened:
                with contextlib.suppress(codex_rpc.RpcError):
                    await rpc.request("thread/unsubscribe", {"threadId": opened})
            await rpc.disconnect()

    async def _steer_input(self, t, text, images, message_id):
        content = core.codex_input(text, images)
        try:
            await t.client.rpc.request("turn/steer", {"threadId": t.client.thread,
                "expectedTurnId": t.client.turn, "input": content})
        except codex_rpc.RpcError:
            raise Refused("conflict", "Codex не принял уточнение — ход мог завершиться; текст сохранён в поле") from None
        return "steer"

    def _done(self, t, failure):
        result = super()._done(t, failure)
        if failure is not None and not t.accepted and not getattr(t, "start_attempted", False):
            result["not_started"] = True
            if getattr(t, "writer_active", False):
                result["code"] = "writer_active"
        return result

    async def _connect_meta(self, project):
        path = await asyncio.to_thread(self.find_codex)
        if path is None:
            raise Refused("unsupported", "Codex не найден на компьютере")
        rpc = self.rpc_factory(path, Path(project))
        await rpc.connect()
        return rpc

    async def subscription_usage(self, root):
        """Только account RPC: не открывает thread и не расходует квоту генерации.

        Старый app-server может знать лимиты, но не usage; отказ одного метода не стирает другой.
        Общий бюджет меньше 30 секунд ожидания сервера студии.
        """
        result = {}
        try:
            async with asyncio.timeout(24), self._usage_meta.use(root) as rpc:
                for key, method, params in (("account", "account/read", {"refreshToken": False}),
                        ("limits", "account/rateLimits/read", {}), ("usage", "account/usage/read", {})):
                    try:
                        value = await rpc.request(method, params)
                        if isinstance(value, dict):
                            result[key] = value
                    except codex_rpc.RpcError as error:
                        if error.transport:
                            raise
        except (TimeoutError, OSError, codex_rpc.RpcError, Refused):
            pass
        return result

    async def reset_usage(self, root, idempotency_key):
        """Одно явное списание; повтор с тем же UUID безопасен на стороне Codex."""
        try:
            async with asyncio.timeout(24), self._usage_meta.use(root) as rpc:
                raw = await rpc.request("account/rateLimitResetCredit/consume", {"idempotencyKey": idempotency_key})
                if not isinstance(raw, dict) or raw.get("outcome") not in (
                        "reset", "alreadyRedeemed", "nothingToReset", "noCredit"):
                    raise Refused("error", "Codex ответил непонятно; повторите с тем же сбросом")
                return {"outcome": raw["outcome"]}
        except codex_rpc.RpcError as error:
            if error.code == -32601:
                raise Refused("unsupported", "Обновите Codex на компьютере для сброса лимита") from None
            raise Refused("error", "Не удалось подтвердить сброс Codex; повторите с тем же сбросом") from None
        except (TimeoutError, OSError):
            raise Refused("error", "Не удалось подтвердить сброс Codex; повторите с тем же сбросом") from None

    async def _metadata(self, project, method, params):
        channel = self._listing_meta if method == "thread/list" else self._meta
        try:
            async with channel.use(project) as rpc:
                return await rpc.request(method, params)
        except codex_rpc.RpcError as error:
            if error.too_large:
                raise Refused("too_large", "Чат Codex слишком большой для чтения мостом") from None
            raise

    async def probe(self, root) -> bool:
        async with self._catalog_lock:
            return await self._probe_catalog(root)

    async def _probe_catalog(self, root) -> bool:
        rpc = None
        try:
            path = await asyncio.to_thread(self.find_codex)
            if path is None:
                self.catalog = None
                return False
            self.version = await asyncio.to_thread(codex_rpc.version, path)
            # Общий metadata app-server держит собственный каталог. Короткий клиент читает
            # свежие модели, не закрывая историю и отдельные процессы выполняемых ходов.
            rpc = self.rpc_factory(path, Path(root))
            await rpc.connect()
            data = await rpc.request("model/list", {"limit": 50})
            result = core.codex_catalogue(data, self.version, EFFORTS)
            if result is None:
                return False
            self.catalog, self.default_efforts, self.efforts, default = result
            self.models = self.catalog["models"]
            try:
                cfg = (await rpc.request("config/read", {"cwd": str(root), "includeLayers": False}))["config"]
                native = await rpc.request("thread/start", {"cwd": str(root), "ephemeral": True})
                model = native.get("model") or cfg.get("model") or default
                level = native.get("reasoningEffort") or cfg.get("model_reasoning_effort")
                _, effort = self._effort(model, None, None, level)
                self.catalog["defaults"] = {"model": model, "effort": effort,
                    "access": permissions.codex_value(native.get("sandbox")) or cfg.get("sandbox_mode")}
                if tid := native.get("thread", {}).get("id"):
                    with contextlib.suppress(codex_rpc.RpcError):
                        await rpc.request("thread/unsubscribe", {"threadId": tid})
            except (codex_rpc.RpcError, KeyError):
                pass
            return bool(self.models)
        except Exception as e:
            log.warning("Codex: каталог: %s", type(e).__name__)
            return False
        finally:
            if rpc is not None:
                await rpc.disconnect()

    def _list_params(self, project, state_db):
        return {"cwd": str(project), "limit": limits.CHATS_MAX, **({"useStateDbOnly": True} if state_db else {}),
                "sortKey": "updated_at", "sourceKinds": ["cli", "vscode", "exec", "appServer"]}

    async def _threads(self, project, rpc=None):
        params = self._list_params(project, rpc is None)

        async def page(cursor):
            query = {**params, **({"cursor": cursor} if cursor else {})}
            if rpc is not None:
                return await rpc.request("thread/list", query)
            return await self._metadata(project, "thread/list", query)

        return await metadata.project_sessions(
            page, rows_key="data", id_key="id", pattern=limits.CHAT_ID,
            belongs=lambda row: same_project(row.get("cwd"), project))

    def _scan(self, project):
        """Полный обход JSONL отдельным app-server в фоне: общий `_meta` и ответ списка его не ждут.
        Сессии, которых нет в готовом индексе (старый CLI, сбой записи), добавляются к следующим спискам."""
        key = _path_key(Path(project).resolve())
        # `refresh` шлёт и фоновый опрос вкладок раз в 20 с: обход — не чаще SCAN_EVERY_SEC на проект.
        if key in self._scans or self.now() - self._scanned.get(key, float("-inf")) < SCAN_EVERY_SEC:
            return self._scans.get(key)
        self._scanned[key] = self.now()

        async def scan():
            rpc = None
            try:
                path = await asyncio.to_thread(self.find_codex)
                if path is None:
                    return
                rpc = self.rpc_factory(path, Path(project))
                await rpc.connect()
                rows, _ = await self._threads(project, rpc)
                indexed = self._indexed.get(key)
                extra = [row for row in rows if indexed is not None and row.get("id") not in indexed]
                if extra:
                    log.info("Codex: полный обход: сессий вне индекса %d", len(extra))
                self._full[key] = extra
            except Exception as e:
                log.warning("Codex: полный обход сессий: %s", type(e).__name__)
            finally:
                if rpc is not None:
                    with contextlib.suppress(Exception):
                        await rpc.disconnect()
                if self._scans.get(key) is task:
                    del self._scans[key]

        task = asyncio.create_task(scan())
        self._scans[key] = task
        return task

    async def chats(self, project, refresh=False):
        return (await self.chat_listing(project, refresh=refresh))[0]

    async def chat_listing(self, project, refresh=False):
        if self.catalog is None:
            return [], False
        # Обычный thread/list также сканирует JSONL для восстановления метаданных — секунды на проект.
        # Готовый индекс отвечает сразу; ручное обновление (`refresh`) сверяет его полным обходом в фоне.
        rows, complete = await self._threads(project)
        key = _path_key(Path(project).resolve())
        self._indexed[key] = {row["id"] for row in rows}
        if refresh:
            self._scan(project)
        if extra := [row for row in self._full.get(key, []) if row.get("id") not in self._indexed[key]]:
            rows = sorted(rows + extra, reverse=True, key=lambda row: row.get("updatedAt")
                          if type(row.get("updatedAt")) in (int, float) else 0)
        aliases = await asyncio.to_thread(self.aliases.load)
        return core.codex_listing(rows[:limits.CHATS_MAX], aliases, project, self.live(), same_project), complete

    async def _own_thread(self, project, chat):
        """Thread чата (с учётом alias студии), если он этого проекта; нет — `not_found`."""
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        try:
            thread = (await self._metadata(project, "thread/read", {"threadId": target, "includeTurns": False})).get("thread", {})
        except codex_rpc.RpcError as e:
            if e.not_found:
                raise Refused("not_found", "нет такого чата") from None
            raise
        if not same_project(thread.get("cwd"), project):
            raise Refused("not_found")
        return target

    async def _manage(self, project, chat, method, params):
        target = await self._own_thread(project, chat)
        try:
            await self._metadata(project, method, {"threadId": target, **params})
        except codex_rpc.RpcError as e:
            if e.not_found:
                raise Refused("not_found", "нет такого чата") from None
            if e.code == -32601:  # метода нет: Codex старше app-server с этой просьбой
                raise Refused("unsupported", "Обновите Codex на компьютере для этой возможности") from None
            raise
        self._histories.clear()

    async def rename_chat(self, project, chat, title):
        """Своё название — имя thread Codex (`thread/name/set`)."""
        await self._manage(project, chat, "thread/name/set", {"name": title})

    async def delete_chat(self, project, chat):
        """«Удалить» — штатный архив Codex (`thread/archive`): из списков уходит, файлы — в его архив сессий."""
        await self._manage(project, chat, "thread/archive", {})

    async def delete_prompt(self, project, chat, message_id):
        target = await self._own_thread(project, chat)
        path = await asyncio.to_thread(self.find_codex)
        if path is None:
            raise Refused("unsupported", "Codex не найден на компьютере")
        rpc = self.rpc_factory(path, project)
        try:
            await rpc.connect()
            await rpc.request("thread/resume", {"threadId": target, "excludeTurns": True, "cwd": str(project)})
            await self._revert_prompt(rpc, project, target, message_id)
        except codex_rpc.RpcError as error:
            if error.writer_active:
                raise Refused("conflict", "Закройте этот чат в другом приложении Codex") from None
            raise Refused("conflict", "Codex не подтвердил удаление. Обновите историю чата") from None
        finally:
            await rpc.disconnect()

    async def _revert_prompt(self, rpc, project, target, message_id):
        params = {"threadId": target, "includeTurns": True}
        source = (await rpc.request("thread/read", params)).get("thread", {})
        if source.get("id") != target or not same_project(source.get("cwd"), project):
            raise Refused("not_found")
        method, request, expected = core.codex_revert(source, target, message_id)
        try:
            await rpc.request(method, request)
            result = (await rpc.request("thread/read", params)).get("thread", {})
            if result.get("id") != target or not core.codex_turns_match(result, expected):
                raise Refused("conflict", "Codex не подтвердил историю после изменения. Обновите чат")
        except codex_rpc.RpcError as error:
            if error.code == -32601:
                raise Refused("unsupported", "Версия Codex не поддерживает изменение этой истории") from None
            raise
        finally:
            self._histories.clear()

    async def history(self, project, chat, before, limit):
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        root = await asyncio.to_thread(project.resolve)
        key = (_path_key(root), target)
        path = self._history_paths.get(key)
        def revision(path):
            if not isinstance(path, str):
                return None
            try:
                source = Path(path).resolve()
                root = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).resolve()
                if not source.is_relative_to(root):
                    return None
                stat = source.stat()
                return stat.st_mtime_ns, stat.st_size
            except OSError:
                return None
        previous = await asyncio.to_thread(revision, path)
        cached = self._histories.get(key, previous)
        if cached is not None:
            return await asyncio.to_thread(core.provider_page, cached, before, limit, "codex")
        started = time.time_ns()
        thread = await self._read_turns(project, target)
        if not same_project(thread.get("cwd"), project):
            raise Refused("not_found")
        items = await asyncio.to_thread(core.codex_dialog, thread)
        path = thread.get("path")
        current = await asyncio.to_thread(revision, path)
        self._history_paths[key] = path
        while len(self._history_paths) > 32:
            self._history_paths.pop(next(iter(self._history_paths)))
        if previous is None and current and current[0] <= started:
            previous = current
        self._histories.put(key, previous, current, items)
        return await asyncio.to_thread(core.provider_page, items, before, limit, "codex")

    async def _read_turns(self, project, thread):
        try:
            data = await self._metadata(project, "thread/read", {"threadId": thread, "includeTurns": True})
        except codex_rpc.RpcError as error:
            if error.not_found:
                raise Refused("not_found", "нет такого чата") from None
            raise
        return data.get("thread", {})

    async def history_image(self, project, chat, message_id, index):
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        source = await self._read_turns(project, target)
        if not same_project(source.get("cwd"), project):
            raise Refused("not_found")
        content = core.codex_image_content(source, message_id)
        return await asyncio.to_thread(history_images.payload, content, index, "codex", project)

    async def fork_chat(self, project, chat, before=None):
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        source = await self._read_turns(project, target)
        if not same_project(source.get("cwd"), project):
            raise Refused("not_found")
        draft, params, expected = core.codex_fork(source, target, project, before)
        if params is None:
            return {"chat": str(uuid.uuid4()), "draft": draft}
        result = await self._metadata(project, "thread/fork", params)
        fork = result.get("thread", {})
        tid = fork.get("id")
        try:
            if not isinstance(tid, str) or not limits.CHAT_ID.fullmatch(tid) or tid == target or not same_project(fork.get("cwd"), project):
                raise Refused("unsupported", "Codex не создал независимую ветку")
            # Старый CLI может проигнорировать неизвестный lastTurnId: проверяем реальный результат.
            if expected is not None:
                copied = await self._read_turns(project, tid)
                if not core.codex_turns_match(copied, expected):
                    raise Refused("unsupported", "Обновите Codex: ветвление до выбранного сообщения не поддерживается")
            chat_id = str(uuid.uuid4())
            await asyncio.to_thread(self.aliases.put, project, chat_id, tid)
            return {"chat": chat_id, "draft": draft}
        finally:
            if isinstance(tid, str) and tid != target:
                with contextlib.suppress(Exception):
                    await self._metadata(project, "thread/unsubscribe", {"threadId": tid})

    async def subagents(self, project, chat):
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        root = await asyncio.to_thread(project.resolve)
        key = (_path_key(root), target)
        async with self._children_lock:
            cached = self._children_cache.get(key)
            if cached is None or not 0 <= self.now() - cached[0] < CHILDREN_CACHE_SEC:
                try:
                    source = (await self._metadata(project, "thread/read", {
                        "threadId": target, "includeTurns": True})).get("thread", {})
                except codex_rpc.RpcError as e:
                    if e.not_found and target == chat:
                        return {"items": []}  # В новом чате Codex ещё не создал thread.
                    raise
                if not same_project(source.get("cwd"), project):
                    raise Refused("not_found")
                children = codex_progress.children([item for turn in source.get("turns", []) for item in turn.get("items", [])], limit=None)
                # Только уже подтверждённые дети; thread/read не захватывает writer сессии.
                gate = asyncio.Semaphore(4)

                async def metrics(row):
                    async with gate:
                        try:
                            child = (await self._metadata(project, "thread/read", {"threadId": row["id"]})).get("thread", {})
                            if not same_project(child.get("cwd"), project):
                                return
                            core.codex_child_metrics(row, child, self.now)
                            usage = await asyncio.to_thread(last_context, child.get("path"))
                            total = ((usage or {}).get("usage") or {}).get("total")
                            if task_metrics.number(total) is not None:
                                row["total_tokens"] = total
                        except (codex_rpc.RpcError, Refused, OSError):
                            pass  # Отказ одного ребёнка не скрывает весь список.

                await asyncio.gather(*(metrics(row) for row in children if row["id"] != target))
                self._children_cache.pop(key, None)
                self._children_cache[key] = (self.now(), children)
                while len(self._children_cache) > CHILDREN_CACHE_MAX:
                    self._children_cache.pop(next(iter(self._children_cache)))
            else:
                children = cached[1]
        return core.codex_children_view(children, self._turns.get(chat), project, target)

    async def subagent_history(self, project, chat, child):
        if child not in {row["id"] for row in (await self.subagents(project, chat))["items"]}:
            raise Refused("not_found", "Подзадача не принадлежит этому чату")
        data = await self._read_turns(project, child)
        if not same_project(data.get("cwd"), project):
            raise Refused("not_found")
        items = await asyncio.to_thread(normalize, data.get("turns", []))
        page = await asyncio.to_thread(sessions.fit, items)
        return {"items": page, "complete": len(page) == len(items)}

    def _effort(self, model, requested, saved, native):
        """Выбор чата для сохранения и фактическое усилие модели."""
        result = core.codex_effort(self.models, self.default_efforts, model, requested, saved, native)
        if result is None:
            raise Refused("invalid", "Выбранная модель Codex не поддерживает это усилие")
        return result

    async def state(self, project, chat, model=None, effort=None, access=None):
        saved = await asyncio.to_thread(self.choices.details, chat)
        model, access = model or saved.get("model"), access or saved.get("access")
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        try:
            thread = (await self._metadata(project, "thread/read", {"threadId": target})).get("thread")
            if not isinstance(thread, dict):
                raise Refused("unsupported", "некорректный ответ Codex при чтении чата")
        except codex_rpc.RpcError as e:
            if not e.not_found:
                raise
            thread = None
        params = core.codex_launch(project, model, access, None, True)
        data = None
        if thread is not None:
            if not same_project(thread.get("cwd"), project):
                raise Refused("not_found")
            # resume захватывает writer исходной сессии. Для чтения настроек нужен только
            # временный снимок; он работает и пока настоящий ход пишет исходную сессию.
            try:
                data = await self._metadata(project, "thread/fork", {"threadId": target, "excludeTurns": True, **params})
            except codex_rpc.RpcError as error:
                if error.code != -32603:
                    raise
                # Codex может прочитать метаданные чата, даже если не может скопировать его журнал.
                # Настройки узнаём из пустой временной сессии, контекст — по-прежнему из исходной.
        if data is None:
            data = await self._metadata(project, "thread/start", params)
        tid = core.codex_temporary(data, target)
        try:
            _, settings = core.codex_settings(self, data, model, effort, saved.get("effort"), access)
            actual_model = settings["model"]
            default_effort = self.default_efforts.get(actual_model)
            if default_effort is None:
                default_effort = next((m.get("defaultReasoningEffort") for m in
                    (await self._metadata(project, "model/list", {"limit": 50})).get("data", [])
                    if m.get("model") == actual_model), None)
            context = await asyncio.to_thread(last_context, (thread or {}).get("path"))
            settings["effort"] = settings["effort"] or default_effort
            return {"settings": settings, "context": context or saved.get("context")}
        finally:
            with contextlib.suppress(codex_rpc.RpcError):
                await self._metadata(project, "thread/unsubscribe", {"threadId": tid})

    async def _run(self, t, text, model, effort, images):
        self._activity(t, "thinking")
        failure, cancelled, requests = None, False, set()
        try:
            text = await self._attachment_text(t, text, t.attachments)
            t.attachments = []
            path = await asyncio.to_thread(self.find_codex)
            if path is None:
                raise Refused("unsupported", "Codex не найден на компьютере")
            target = await asyncio.to_thread(self.aliases.target, t.project, t.chat)
            saved_model, saved_effort = await asyncio.to_thread(self.choices.get, t.chat)
            saved = await asyncio.to_thread(self.choices.details, t.chat)
            t.access = t.access or saved.get("access")
            t.policy.check(t.access, None)
            t.context = saved.get("context")
            model = model or saved_model
            rpc = self.rpc_factory(path, t.project)
            client = t.client = _TurnClient(rpc)
            await rpc.connect()
            if t.stopped or t.closing:
                return
            config = await asyncio.to_thread(lambda: mcp.codex(mcp.load(store.home(), t.project, "codex")))
            params = core.codex_launch(t.project, model, t.access, config, False)
            # Новая сессия студии не существует в Codex. Для внешней сессии ошибка чтения не создаёт новый чат.
            data = None
            known = target != t.chat or t.chat in await asyncio.to_thread(self.aliases.load)
            if not known:
                try:
                    data = await rpc.request("thread/read", {"threadId": target})
                    known = True
                except codex_rpc.RpcError as e:
                    if not e.not_found:
                        raise
            if known:
                if data is None:
                    data = await rpc.request("thread/read", {"threadId": target})
                if not same_project(data.get("thread", {}).get("cwd"), t.project):
                    raise Refused("not_found")
                data = await rpc.request("thread/resume", {"threadId": target, "excludeTurns": True, **params})
            else:
                data = await rpc.request("thread/start", params)
            thread = data["thread"]
            target = thread["id"]
            if not limits.CHAT_ID.fullmatch(target) or not same_project(thread.get("cwd"), t.project):
                raise Refused("not_found")
            client.thread = target
            effort, t.settings = core.codex_settings(self, data, model, effort, saved_effort, t.access)
            self._send(t, {"k": "settings", **t.settings})
            if not known:
                await asyncio.to_thread(self.aliases.put, t.project, t.chat, target)
            if t.stopped or t.closing:
                return
            await asyncio.to_thread(self.choices.put, t.chat, model, effort)
            if t.access is not None:
                await asyncio.to_thread(self.choices.update, t.chat, access=t.access)
            content = core.codex_input(text, images)
            params = core.codex_turn(t, target, model, effort, data.get("reasoningEffort"), content)
            if t.replace_message_id is not None:
                await self._revert_prompt(rpc, t.project, target, t.replace_message_id)
                if t.stopped or t.closing:
                    return
            t.start_attempted = True
            data = await rpc.request("turn/start", params)
            client.turn = data["turn"]["id"]
            self._accepted(t)
            if t.stopped or t.closing:
                await client.interrupt()
            while True:
                frame = await rpc.inbox.get()
                if frame is None:
                    raise codex_rpc.RpcError()
                p = frame.get("params", {})
                if "id" in frame:
                    # Принадлежность потока — на момент прихода запроса, а не когда до него дойдёт задача.
                    frame["family"] = p.get("threadId") == target or p.get("threadId") in t.subtasks
                    task = asyncio.create_task(self._request(t, frame))
                    requests.add(task)
                    task.add_done_callback(requests.discard)
                    continue
                if self._family(t, frame.get("method"), p) or p.get("threadId") != target:
                    continue
                if frame.get("method") == "turn/completed":
                    if p.get("turn", {}).get("id") != client.turn:
                        continue
                    async with self._next_queue_input(t, wait=p.get("turn", {}).get("status") == "completed"):
                        failure, send_next = core.codex_completion(t, p.get("turn", {}))
                        if send_next:
                            message_id, extra_text, extra_images = t.queued[0]
                            content = core.codex_input(extra_text, extra_images, queued=True)
                            client.turn = None
                            try:
                                next_turn = await rpc.request("turn/start", {**params, "input": content})
                            except codex_rpc.RpcError as exc:
                                if exc.transport or exc.too_large:
                                    t.queue_meta.get(message_id, {})["uncertain"] = True
                                raise
                            client.turn = next_turn["turn"]["id"]
                            self._queued_sent(t, message_id)
                            if t.stopped or t.closing:
                                await client.interrupt()
                            continue
                        t.finishing = True
                    break
                self._notification(t, frame["method"], p)
        except asyncio.CancelledError:
            cancelled = True
        except Refused as e:
            failure = e.message
        except codex_rpc.RpcError as e:
            log.warning("ход %s: Codex RPC %s: %s", t.turn, e.method or "?", e.code)
            t.writer_active = e.writer_active
            failure = ("Этот чат занят другим процессом Codex — завершите его работу с чатом и повторите отправку"
                       if e.writer_active else "Codex не ответил — проверьте вход и журнал Codex на компьютере")
        except Exception as e:
            log.warning("ход %s: Codex: %s", t.turn, type(e).__name__)
            failure = "Codex не ответил — проверьте вход и журнал Codex на компьютере"
        finally:
            for task in list(requests):
                task.cancel()
            await asyncio.gather(*requests, return_exceptions=True)
            self._output_done(t)
            await self._finish(t, False, failure)
        if cancelled:
            raise asyncio.CancelledError

    def _notification(self, t, method, p):
        core.codex_notification(self, t, method, p)

    def _step_output(self, t, step):
        """`step_update` вывода шага: сразу, если прошлый ушёл не позже `STEP_UPDATE_SEC` назад; иначе одна
        отложенная отправка последнего состояния. Снимок `watch` читает `t.feed` и паузы не ждёт."""
        flushes, sent = vars(t).setdefault("output_flush", {}), vars(t).setdefault("output_sent", {})
        sid = step["id"]
        if sid in flushes:
            return
        wait = STEP_UPDATE_SEC - (self.monotonic() - sent.get(sid, float("-inf")))

        def update():
            sent[sid] = self.monotonic()
            self._send(t, {"k": "step_update", "id": sid, "text": step["text"],
                           "output_truncated": step["output_truncated"]})

        if wait <= 0:
            update()
            return

        async def later():
            await self.sleep(wait)
            if flushes.get(sid) is task:
                del flushes[sid]
                update()

        task = flushes[sid] = asyncio.create_task(later())

    def _output_done(self, t, sid=None):
        """Итог шага (`sid`) — снять его отложенный `step_update`: `result` несёт весь вывод. Конец хода — отложенные
        уходят сразу, до `done`: шаг без итога (остановка посреди команды) сохраняет последний вывод."""
        flushes = vars(t).get("output_flush", {})
        for key in [sid] if sid is not None else list(flushes):
            if (task := flushes.pop(key, None)) is not None:
                task.cancel()
                step = next((s for s in t.feed.steps if s["id"] == key), None)
                if sid is None and step is not None:
                    self._send(t, {"k": "step_update", "id": key, "text": step["text"],
                                   "output_truncated": step["output_truncated"]})

    def _family(self, t, method, p):
        """Субагенты этого хода: потоки, порождённые им (`collabAgentToolCall.receiverThreadIds` от потока
        хода или уже известного субагента, `thread/started` с `parentThreadId` из них же). Их запросы
        получают карточку; события самих субагентов — только статусом в сводке. True — событие субагента."""
        return core.codex_family(self, t, method, p)

    def _adopt(self, t, child, name):
        core.codex_adopt(self, t, child, name)

    @staticmethod
    def _subtask_name(t, child):
        row = next((row for row in t.progress.get("agents", []) if row["id"] == child), {})
        return t.subtasks.get(child) or row.get("title") or f"Агент {child[:8]}"

    async def _request(self, t, frame):
        try:
            await self._request_card(t, frame)
        except Exception as e:
            log.warning("ход %s: запрос Codex: %s", t.turn, type(e).__name__)
            try:
                await t.client.rpc.send({"id": frame["id"],
                                         "error": {"code": -32603, "message": "Request failed"}})
            except Exception:
                pass

    async def _request_card(self, t, frame):
        method, p = frame["method"], frame.get("params", {})
        thread = p.get("threadId")
        # Чужой поток — отказ; субагент этого хода — та же карточка с его именем, ответ — тем же id запроса.
        if not frame.get("family", True) or thread != t.client.thread and (
                not isinstance(thread, str) or thread not in t.subtasks):
            await t.client.rpc.send({"id": frame["id"], "error": {"code": -32601, "message": "Unsupported request"}})
            return
        subtask = self._subtask_name(t, thread) if thread != t.client.thread else None
        rid = secrets.token_hex(8)
        if method == "item/tool/requestUserInput":
            questions = core.codex_questions(p)
            if not questions:
                await t.client.rpc.send({"id": frame["id"],
                    "error": {"code": -32602, "message": "Invalid questions"}})
                return
            event = events.bound({"k": "ask", "request_id": rid, "kind": "question", "questions": questions})
        else:
            event = core.codex_approval(method, p, t.feed.steps, rid)
        if event is None:
            await t.client.rpc.send({"id": frame["id"], "error": {"code": -32601, "message": "Unsupported request"}})
            return
        if subtask:
            event["subtask"] = events.clip(subtask, 200)
        ask = _Ask(event, asyncio.get_running_loop().create_future(), {"frame": frame}, [])
        t.asks[rid] = ask
        self._activity(t, "waiting")
        self._send(t, event)
        try:
            result = await ask.future
            if result is not None:
                await t.client.rpc.send({"id": frame["id"], "result": result})
        finally:
            if t.asks.get(rid) is ask:
                del t.asks[rid]
                self._send(t, {"k": "asked", "request_id": rid})
                if not (t.stopped or t.closing or t.finishing):
                    self._activity(t, "thinking")

    def answer(self, pid, chat, request_id, decision, message, answers):
        if decision not in ("allow", "always", "deny"):
            raise Refused("invalid")
        t = self._turn(pid, chat)
        ask = t.asks.get(request_id) if t is not None else None
        if ask is None:
            raise Refused("gone")
        result = core.codex_answer(ask.data["frame"], ask.event, decision, answers)
        self._settle(t, request_id, result)

    def _deny_all(self, t):
        for rid, ask in list(t.asks.items()):
            method = ask.data["frame"]["method"]
            result = ({"permissions": {}, "scope": "turn"} if method == "item/permissions/requestApproval"
                      else {"answers": {}} if method == "item/tool/requestUserInput" else {"decision": "cancel"})
            self._settle(t, rid, result)

    async def close(self, final=False, hold=False):
        await super().close(final=final, hold=hold)
        self._histories.clear()
        self._history_paths.clear()
        self._children_cache.clear()
        scans = list(self._scans.values())
        for task in scans:
            task.cancel()
        await asyncio.gather(*scans, return_exceptions=True)
        self._full.clear()
        self._indexed.clear()
        self._scanned.clear()
        await self._meta.close()
        await self._listing_meta.close()
        await self._usage_meta.close()
