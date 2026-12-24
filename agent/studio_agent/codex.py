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
from datetime import datetime
from pathlib import Path

from . import codex_progress, codex_rpc, diffs, events, history_images, host, limits, mcp, metadata, permissions, sessions, store, task_metrics, timeline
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
        result, updated_at, model, collecting = None, None, None, True
        for line in reversed(lines):
            try:
                row = json.loads(line)
                payload = row.get("payload", {})
                if payload.get("type") == "token_count":
                    info = payload.get("info") or {}
                    current = permissions.context((info.get("last_token_usage") or {}).get("total_tokens"),
                                                  info.get("model_context_window"),
                                                  permissions.token_usage(info.get("total_token_usage")))
                    if current and collecting:
                        if result is not None and current != result:
                            if model is not None:
                                break
                            collecting = False
                            continue
                        result = current
                        # CLI повторяет счётчики при обновлении лимитов. Они не продлевают кэш:
                        # берём первую запись последнего изменения, а не последний timestamp.
                        updated_at, model = None, None
                        stamp = row.get("timestamp")
                        if isinstance(stamp, str):
                            parsed = datetime.fromisoformat(stamp)
                            if parsed.tzinfo is not None:
                                updated_at = parsed.timestamp()
                elif row.get("type") == "turn_context" and result is not None and model is None:
                    model = payload.get("model")
                    if not collecting:
                        break
            except (ValueError, AttributeError):
                continue
        if result is not None:
            if updated_at is not None and updated_at > 0 and isinstance(model, str):
                result["cache"] = {"updated_at": updated_at, "model": model}
            return result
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


def web_search(item):
    action = item.get("action")
    action = action if isinstance(action, dict) else {}
    query = item.get("query")
    if not isinstance(query, str) or not query:
        query = action.get("query")
    fields = {"query": query, "url": action.get("url"), "pattern": action.get("pattern"), "action": action.get("type")}
    data = {key: value for key, value in fields.items() if isinstance(value, str) and value}
    if isinstance(queries := action.get("queries"), list):
        data["queries"] = [query for query in queries[:20] if isinstance(query, str)]
    if not data:
        data["query"] = ""
    results = item.get("results")
    if not isinstance(results, list):
        return data, ""
    rows = []
    for result in results[:20]:
        if not isinstance(result, dict):
            continue
        lines = [events.clip(value, size) for key, size in (("title", 300), ("url", 2048), ("snippet", 500))
                 if isinstance(value := result.get(key), str) and value]
        if lines:
            rows.append("\n".join(lines))
    return data, "\n\n".join(rows)


def step_of(item):
    kind = item.get("type")
    if kind == "commandExecution":
        tool, data = "Shell", {"command": item.get("command"), "cwd": item.get("cwd")}
        output = item.get("aggregatedOutput")
        text = output if isinstance(output, str) else ""
    elif kind == "fileChange":
        tool, data, text = "Edit", {"changes": item.get("changes", [])}, ""
    elif kind in ("mcpToolCall", "dynamicToolCall"):
        tool, data = item.get("tool", kind), item.get("arguments", {})
        text = json.dumps(item.get("result") or item.get("contentItems") or item.get("error") or "", ensure_ascii=False)
    elif kind == "webSearch":
        tool = "WebSearch"
        data, text = web_search(item)
    elif kind == "collabAgentToolCall":
        tool, data, text = item.get("tool", "Agent"), {"prompt": item.get("prompt", "")}, ""
    else:
        return None
    step = {"id": item["id"], "tool": tool, "input": events.clip(data),
            "text": events.clip(text), "error": item.get("status") in ("failed", "declined")}
    status = item.get("status")
    if status in ("inProgress", "completed", "failed", "declined"):
        step["status"] = {"inProgress": "running", "declined": "failed"}.get(status, status)
    for source, key in (("durationMs", "duration_ms"), ("exitCode", "exit_code")):
        if type(item.get(source)) is int:
            step[key] = item[source]
    if kind == "commandExecution":
        if len(text) > limits.CLIP:
            step["output_truncated"] = True
        if isinstance(item.get("processId"), str):
            step["process_id"] = item["processId"][:200]
        if item.get("exitCode") not in (None, 0):
            step.update(error=True, status="failed")
    elif kind == "collabAgentToolCall":
        step["agents"] = codex_progress.children([item])
    if (kind == "dynamicToolCall" and item.get("success") is False
            or kind == "mcpToolCall" and item.get("error") is not None):
        step.update(error=True, status="failed")
    if kind == "fileChange" and item.get("status") == "completed":
        if changes := diffs.codex(item.get("changes")):
            step["changes"] = changes
    return events.bound(step)


def spawned(thread):
    """`thread/started` субагента: (родительский поток, имя). Thread v2 несёт `parentThreadId` и
    `agentNickname`/`agentRole`; источник `subAgent.thread_spawn` — запасной путь того же смысла."""
    source = thread.get("source")
    sub = source.get("subAgent") if isinstance(source, dict) else None
    spawn = sub.get("thread_spawn") or sub.get("threadSpawn") if isinstance(sub, dict) else None
    spawn = spawn if isinstance(spawn, dict) else {}
    parent = thread.get("parentThreadId") or spawn.get("parent_thread_id") or spawn.get("parentThreadId")
    name = next((value.strip()[:200] for value in (thread.get("agentNickname"), spawn.get("agent_nickname"),
                 thread.get("agentRole"), spawn.get("agent_role"), spawn.get("agent_path"))
                 if isinstance(value, str) and value.strip()), None)
    return parent, name


def _seconds(value, scale=1):
    return value / scale if type(value) is int and 0 < value <= 8_640_000_000_000 * scale else None


def normalize(turns):
    out = []
    for turn in turns:
        answer = None
        started = _seconds(turn.get("startedAt"))
        completed = _seconds(turn.get("completedAt"))
        for item_index, item in enumerate(turn.get("items", [])):
            if item.get("type") == "userMessage":
                item_time = _seconds(item.get("startedAtMs"), 1000) or _seconds(item.get("completedAtMs"), 1000)
                content = item.get("content", [])
                text = "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
                images = history_images.references(content)
                out.append({"id": item["id"], "role": "user", "text": text, "steps": [],
                            "time": item_time or (started if item_index == 0 else None),
                            **({"images": images} if images else {}),
                            **({"forkable": False} if item_index else {})})
                answer = None
                continue
            step = step_of(item)
            text = item.get("text", "") if item.get("type") == "agentMessage" else ""
            if not step and not text:
                continue
            if answer is None:
                answer = {"id": item["id"], "role": "assistant", "text": "", "steps": [], "time": None}
                out.append(answer)
            if stamp := _seconds(item.get("completedAtMs"), 1000):
                answer["time"] = max(answer["time"] or 0, stamp)
            if step:
                timeline.append_step(answer, step)
            if text:
                timeline.append_text(answer, ("\n\n" if answer["text"] else "") + text,
                                     block=item.get("id"), phase=item.get("phase"))
        if answer is not None:
            answer["time"] = completed or answer["time"]
            agents = codex_progress.children(turn.get("items", []))
            if agents:
                answer["progress"] = {"agents": agents}
    return [timeline.compact(message) for message in out]


def editable_prompt(thread):
    """Один пользовательский запрос последнего завершённого хода, без отправленных уточнений."""
    turns = thread.get("turns") or []
    if not turns or thread.get("historyMode") not in (None, "paginated"):
        return None
    turn = turns[-1]
    if turn.get("status") not in ("completed", "failed", "interrupted") or not turn.get("id"):
        return None
    users = [item for item in turn.get("items", []) if item.get("type") == "userMessage"]
    if len(users) == 1 and users[0].get("id") and users[0] is turn["items"][0]:
        return turn["id"], users[0]["id"]
    return None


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
        content = [{"type": "image", "url": f"data:{i['mime']};base64,{i['data']}"} for i in images]
        if text.strip():
            content.append({"type": "text", "text": text})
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
            entries = data.get("data")
            if not isinstance(entries, list):
                return False
            rows = [row for row in entries if isinstance(row, dict)]
            models = []
            defaults = {}
            for m in rows:
                value = m.get("model")
                if not isinstance(value, str):
                    continue
                defaults[value] = m.get("defaultReasoningEffort")
                if m.get("hidden") or not limits.MODEL_ID.fullmatch(value):
                    continue
                options = m.get("supportedReasoningEfforts")
                efforts = set()
                if isinstance(options, list):
                    for option in options:
                        if isinstance(option, dict) and (effort := option.get("reasoningEffort")) in EFFORTS:
                            efforts.add(effort)
                models.append({"id": value, "label": str(m.get("displayName") or value)[:100],
                               "efforts": [e for e in EFFORTS if e in efforts]})
            if not models:
                return False
            self.models = models[:50]
            self.default_efforts = defaults
            self.efforts = [e for e in EFFORTS if any(e in m["efforts"] for m in self.models)]
            # Старая Studio разрывает канал при неизвестном усилии в общем списке hello.
            # Новая читает persistent из списка конкретной модели.
            self.catalog = {"version": self.version, "models": self.models,
                            "efforts": [e for e in self.efforts if e != "persistent"]}
            try:
                cfg = (await rpc.request("config/read", {"cwd": str(root), "includeLayers": False}))["config"]
                default = next((m for m in rows if m.get("isDefault")), {})
                native = await rpc.request("thread/start", {"cwd": str(root), "ephemeral": True})
                model = native.get("model") or cfg.get("model") or default.get("model")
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
        reverse = {v["thread"]: k for k, v in aliases.items() if isinstance(v, dict)
                   and same_project(v.get("project"), project) and isinstance(v.get("thread"), str)}
        live, items = self.live(), []
        for thread in rows[:limits.CHATS_MAX]:
            tid = thread["id"]
            chat = reverse.get(tid, tid)
            items.append({"chat": chat, "engine": "codex", "title": (thread.get("name") or thread.get("preview") or "")[:200],
                          "created": thread.get("createdAt"), "modified": thread.get("updatedAt"),
                          "tag": "studio" if tid in reverse else None, "running": chat in live,
                          "asking": bool(live.get(chat))})
        return items, complete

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
        point = editable_prompt(source)
        if point is None or point[1] != message_id:
            raise Refused("conflict", "Выбранное сообщение больше не является последним отдельным заданием")
        expected = [turn["id"] for turn in source["turns"][:-1]]
        try:
            if source.get("historyMode") == "paginated":
                await rpc.request("thread/revert", {"threadId": target, "beforeTurnId": point[0]})
            else:
                await rpc.request("thread/rollback", {"threadId": target, "numTurns": 1})
            result = (await rpc.request("thread/read", params)).get("thread", {})
            actual = result.get("turns")
            if result.get("id") != target or not isinstance(actual, list) or [turn.get("id") for turn in actual] != expected:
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
            total = len(cached)
            end = min(before, total) if before is not None else total
            page = await asyncio.to_thread(sessions.fit, cached[max(0, end - limit):end], budget=512 * 1024)
            return {"items": page, "start": end - len(page), "total": total, "engine": "codex"}
        started = time.time_ns()
        try:
            data = await self._metadata(project, "thread/read", {"threadId": target, "includeTurns": True})
        except codex_rpc.RpcError as e:
            if e.not_found:
                raise Refused("not_found", "нет такого чата") from None
            raise
        thread = data.get("thread", {})
        if not same_project(thread.get("cwd"), project):
            raise Refused("not_found")
        items = await asyncio.to_thread(normalize, thread.get("turns", []))
        if point := editable_prompt(thread):
            for item in reversed(items):
                if item["role"] == "user" and item["id"] == point[1]:
                    item["editable"] = True
                    break
        path = thread.get("path")
        current = await asyncio.to_thread(revision, path)
        self._history_paths[key] = path
        while len(self._history_paths) > 32:
            self._history_paths.pop(next(iter(self._history_paths)))
        if previous is None and current and current[0] <= started:
            previous = current
        self._histories.put(key, previous, current, items)
        total = len(items)
        end = min(before, total) if before is not None else total
        page = await asyncio.to_thread(sessions.fit, items[max(0, end - limit):end], budget=512 * 1024)
        return {"items": page, "start": end - len(page), "total": total, "engine": "codex"}

    async def history_image(self, project, chat, message_id, index):
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        try:
            source = (await self._metadata(project, "thread/read", {"threadId": target, "includeTurns": True})).get("thread", {})
        except codex_rpc.RpcError as error:
            if error.not_found:
                raise Refused("not_found", "нет такого чата") from None
            raise
        if not same_project(source.get("cwd"), project):
            raise Refused("not_found")
        for turn in source.get("turns", []):
            for message in turn.get("items", []):
                if message.get("type") == "userMessage" and message.get("id") == message_id:
                    return await asyncio.to_thread(history_images.payload, message.get("content"), index, "codex", project)
        raise Refused("not_found", "Сообщение отсутствует в этом чате")

    async def fork_chat(self, project, chat, before=None):
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        source = (await self._metadata(project, "thread/read", {"threadId": target, "includeTurns": True})).get("thread", {})
        if not same_project(source.get("cwd"), project):
            raise Refused("not_found")
        turns = source.get("turns", [])
        if any(turn.get("status") == "inProgress" for turn in turns):
            raise Refused("running", "Дождитесь завершения исходной сессии")
        draft, last_turn = "", None
        if before is not None:
            selected = next(((index, item_index, item) for index, turn in enumerate(turns)
                             for item_index, item in enumerate(turn.get("items", []))
                             if item.get("type") == "userMessage" and item.get("id") == before), None)
            if selected is None:
                raise Refused("invalid", "Точка ветвления отсутствует в истории")
            index, item_index, item = selected
            if item_index:
                raise Refused("unsupported", "Codex поддерживает ветвление по началу хода; выберите его первое сообщение")
            draft = "\n".join(block.get("text", "") for block in item.get("content", []) if block.get("type") == "text")[:100_000]
            if index == 0:
                return {"chat": str(uuid.uuid4()), "draft": draft}
            last_turn = turns[index - 1]["id"]
        result = await self._metadata(project, "thread/fork", {"threadId": target, "cwd": str(project), "excludeTurns": True,
                                      **({"lastTurnId": last_turn} if last_turn is not None else {})})
        fork = result.get("thread", {})
        tid = fork.get("id")
        try:
            if not isinstance(tid, str) or not limits.CHAT_ID.fullmatch(tid) or tid == target or not same_project(fork.get("cwd"), project):
                raise Refused("unsupported", "Codex не создал независимую ветку")
            # Старый CLI может проигнорировать неизвестный lastTurnId: проверяем реальный результат.
            if last_turn is not None:
                copied = (await self._metadata(project, "thread/read", {"threadId": tid, "includeTurns": True})).get("thread", {})
                if [turn.get("id") for turn in copied.get("turns", [])] != [turn.get("id") for turn in turns[:index]]:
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
                            state = child.get("status") or {}
                            state = state.get("type") if isinstance(state, dict) else state
                            if state == "active":
                                row["status"] = "running"
                            elif state == "idle" and row.get("status") in (*task_metrics.ACTIVE, "unknown"):
                                row["status"] = "completed"
                            started = task_metrics.timestamp(child.get("createdAt"))
                            ended = task_metrics.timestamp(child.get("updatedAt"))
                            if started is not None:
                                row["started_at"] = started
                            if row.get("status") in task_metrics.TERMINAL and ended is not None:
                                task_metrics.update(row, now=self.now(), ended=True, patch={"end_time": ended})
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
        rows = {row["id"]: dict(row) for row in children}
        current = self._turns.get(chat)
        if current is not None and current.project == project:
            for row in current.progress.get("agents", []):
                rows[row["id"]] = {**rows.get(row["id"], {}), **row}
        return {"items": [row for row in rows.values() if row["id"] != target]}

    async def subagent_history(self, project, chat, child):
        if child not in {row["id"] for row in (await self.subagents(project, chat))["items"]}:
            raise Refused("not_found", "Подзадача не принадлежит этому чату")
        data = (await self._metadata(project, "thread/read", {"threadId": child, "includeTurns": True})).get("thread", {})
        if not same_project(data.get("cwd"), project):
            raise Refused("not_found")
        items = await asyncio.to_thread(normalize, data.get("turns", []))
        page = await asyncio.to_thread(sessions.fit, items)
        return {"items": page, "complete": len(page) == len(items)}

    def _effort(self, model, requested, saved, native):
        """Выбор чата для сохранения и фактическое усилие модели."""
        levels = next((m.get("efforts") for m in self.models if m["id"] == model), None)
        if levels is not None:
            if requested and requested not in levels:
                raise Refused("invalid", "Выбранная модель Codex не поддерживает это усилие")
            if saved not in levels:
                saved = None
            # app-server может вернуть глобальный persistent даже у несовместимой модели.
            if native == "persistent" and native not in levels:
                native = None
        choice = requested or saved
        return choice, choice or native or self.default_efforts.get(model)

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
        params = {"cwd": str(project), "ephemeral": True}
        if model:
            params["model"] = model
        params.update(permissions.codex_start(access))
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
        temporary = data.get("thread")
        tid = temporary.get("id") if isinstance(temporary, dict) else None
        if not isinstance(tid, str) or tid == target or temporary.get("ephemeral") is not True:
            raise Refused("unsupported", "обновите Codex: недоступно безопасное чтение состояния чата")
        try:
            actual_model = data.get("model") or model
            _, actual_effort = self._effort(actual_model, effort, saved.get("effort"), data.get("reasoningEffort"))
            default_effort = self.default_efforts.get(actual_model)
            if default_effort is None:
                default_effort = next((m.get("defaultReasoningEffort") for m in
                    (await self._metadata(project, "model/list", {"limit": 50})).get("data", [])
                    if m.get("model") == actual_model), None)
            context = await asyncio.to_thread(last_context, (thread or {}).get("path"))
            return {"settings": {"model": actual_model,
                        "effort": actual_effort or default_effort,
                        "access": permissions.codex_value(data.get("sandbox")) or access,
                        "approval": data.get("approvalPolicy")}, "context": context or saved.get("context")}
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
            params = {"cwd": str(t.project), **permissions.codex_start(t.access)}
            config = await asyncio.to_thread(lambda: mcp.codex(mcp.load(store.home(), t.project, "codex")))
            if config:
                params["config"] = config
            if model is not None:
                params["model"] = model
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
            actual_model = data.get("model") or model
            native_effort = data.get("reasoningEffort")
            effort, actual_effort = self._effort(actual_model, effort, saved_effort, native_effort)
            t.settings = {"model": actual_model,
                          "effort": actual_effort,
                          "access": permissions.codex_value(data.get("sandbox")) or t.access,
                          "approval": data.get("approvalPolicy")}
            self._send(t, {"k": "settings", **t.settings})
            if not known:
                await asyncio.to_thread(self.aliases.put, t.project, t.chat, target)
            if t.stopped or t.closing:
                return
            await asyncio.to_thread(self.choices.put, t.chat, model, effort)
            if t.access is not None:
                await asyncio.to_thread(self.choices.update, t.chat, access=t.access)
            content = [{"type": "image", "url": f"data:{i['mime']};base64,{i['data']}"} for i in images]
            if text.strip():
                content.append({"type": "text", "text": text})
            params = {"threadId": target, "input": content, **permissions.codex_turn(t.access)}
            if model is not None:
                params["model"] = model
            if effort is not None or (native_effort and actual_effort and native_effort != actual_effort):
                params["effort"] = actual_effort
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
                        result = p.get("turn", {})
                        status = result.get("status")
                        if status == "interrupted":
                            t.stopped = True
                        elif status == "failed":
                            failure = "Codex: " + events.clip((result.get("error") or {}).get("message", "ошибка хода"), 280)
                        elif status != "completed":
                            failure = "Codex: неизвестное состояние завершения хода"
                        if t.queued and result.get("status") == "completed" and not (t.stopped or t.closing or t.queue_expired):
                            message_id, extra_text, extra_images = t.queued[0]
                            content = [{"type": "text", "text": extra_text}] if extra_text.strip() else []
                            content += [{"type": "image", "url": f"data:{i['mime']};base64,{i['data']}"} for i in extra_images]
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
        if method == "thread/tokenUsage/updated":
            usage = p.get("tokenUsage") or {}
            total = permissions.token_usage(usage.get("total"))
            client = t.client
            if client is not None and client.turn and p.get("turnId") == client.turn:
                # `total` — за поток; первая сводка текущего хода содержит приращение в `last`.
                # Повторные и запоздалые сводки не увеличивают расход.
                latest = permissions.token_usage(usage.get("last")) or {}
                increment = {}
                for key in ("total", "output"):
                    cumulative = (total or {}).get(key)
                    if cumulative is None:
                        continue
                    previous = client.accounted_tokens.get(key)
                    if previous is None and key in latest and latest[key] <= cumulative:
                        previous = cumulative - latest[key]
                    if previous is not None and cumulative >= previous:
                        client.accounted_tokens[key] = cumulative
                        increment[key] = cumulative - previous
                self._add_turn_tokens(t, increment)
            current = permissions.context((usage.get("last") or {}).get("totalTokens"), usage.get("modelContextWindow"),
                                          total)
            if current:
                previous = {key: value for key, value in (t.context or {}).items() if key != "cache"}
                if current != previous:
                    current["cache"] = {"updated_at": self.now(), "model": (t.settings or {}).get("model")}
                elif t.context.get("cache"):
                    current["cache"] = t.context["cache"]
                t.context = current
                self._send(t, {"k": "context", **t.context})
            elif total:
                t.context = {**(t.context or {}), "usage": total}
                self._send(t, {"k": "context", **t.context})
        elif method == "item/agentMessage/delta":
            delta = p.get("delta", "")
            self._activity(t, "responding")
            t.feed.text += delta
            self._send(t, {"k": "text", "text": delta, **({"block": p["itemId"]} if p.get("itemId") else {}),
                           **({"phase": t.message_phase} if getattr(t, "message_phase", None) else {})})
        elif method in ("turn/diff/updated", "turn/plan/updated"):
            if method == "turn/diff/updated" and isinstance(p.get("diff"), str):
                update = {"changes": codex_progress.patch_summary(p["diff"])}
            elif method == "turn/plan/updated" and isinstance(p.get("plan"), list):
                update = {"plan": codex_progress.plan(p["plan"])}
            else:
                return
            t.progress.update(update)
            self._send(t, {"k": "progress", **update})
        elif method in ("item/commandExecution/outputDelta", "item/mcpToolCall/progress",
                        "item/commandExecution/terminalInteraction"):
            step = next((s for s in t.feed.steps if s["id"] == p.get("itemId")), None)
            if step is None:
                return
            if method.endswith("outputDelta") and isinstance(p.get("delta"), str):
                output = step["text"] + p["delta"]
                step["text"] = output[-limits.CLIP:]
                step["output_truncated"] = len(output) > limits.CLIP or step.get("output_truncated", False)
                self._step_output(t, step)
            elif method.endswith("terminalInteraction"):
                step["process_id"] = str(p.get("processId", ""))[:200]
                self._send(t, {"k": "step_update", "id": step["id"], "process_id": step["process_id"]})
            elif isinstance(p.get("message"), str):
                step["progress_message"] = p["message"][:500]
                self._send(t, {"k": "step_update", "id": step["id"], "progress_message": step["progress_message"]})
        elif method in ("item/reasoning/summaryTextDelta", "item/reasoning/textDelta"):
            self._activity(t, "thinking")
        elif method in ("item/started", "item/completed"):
            item = p.get("item", {})
            if item.get("type") in ("collabAgentToolCall", "subAgentActivity"):
                t.progress["agents"] = codex_progress.children([item], t.progress.get("agents", []))
                self._send(t, {"k": "progress", "agents": t.progress["agents"]})
            if item.get("type") == "reasoning":
                self._activity(t, "thinking")
                return
            if item.get("type") == "agentMessage":
                if method == "item/started":
                    t.message_phase = item.get("phase")
                    self._activity(t, "responding")
                if method == "item/started" and t.feed.text and not t.feed.text.endswith("\n"):
                    t.feed.text += "\n\n"
                    self._send(t, {"k": "text", "text": "\n\n", "block": item.get("id"),
                                   **({"phase": item["phase"]} if item.get("phase") else {})})
                return
            step = step_of(item)
            if step is None:
                return
            old = next((s for s in t.feed.steps if s["id"] == step["id"]), None)
            if old is not None and item.get("type") == "commandExecution" and item.get("aggregatedOutput") is None:
                step["text"] = old["text"]
                if old.get("output_truncated"):
                    step["output_truncated"] = True
            if old is None:
                t.feed.steps.append(step)
                self._send(t, {"k": "step", **{k: v for k, v in step.items() if k not in ("text", "error")}})
            else:
                old.update(step)
            if method == "item/completed":
                if old is not None:
                    old.pop("progress_message", None)
                self._output_done(t, step["id"])  # итог несёт весь вывод: отложенный `step_update` не нужен
                self._send(t, {"k": "result", **step})
                self._activity(t, "thinking")
            else:
                self._activity(t, "tool", step["tool"])
        elif method == "serverRequest/resolved":
            for rid, ask in list(t.asks.items()):
                if ask.data["frame"]["id"] == p.get("requestId"):
                    self._settle(t, rid, None)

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
        family = {t.client.thread, *t.subtasks} - {None}
        if method == "thread/started":
            thread = p.get("thread")
            if isinstance(thread, dict):
                parent, name = spawned(thread)
                if parent in family:
                    self._adopt(t, thread.get("id"), name)
            return False
        sender = p.get("threadId")
        if sender not in family:
            return False
        item = p.get("item") if isinstance(p.get("item"), dict) else {}
        if method in ("item/started", "item/completed") and item.get("type") == "collabAgentToolCall":
            for child in item.get("receiverThreadIds") or []:
                self._adopt(t, child, None)
        if sender == t.client.thread:
            return False
        rows = t.progress.get("agents", [])
        if method in ("item/started", "item/completed") and item.get("type") == "collabAgentToolCall":
            rows = codex_progress.children([item], rows)
        elif method in ("turn/started", "turn/completed"):
            status = "running" if method == "turn/started" else {
                "completed": "completed", "interrupted": "interrupted", "failed": "errored"}.get(
                (p.get("turn") or {}).get("status"), "unknown")
            rows = [task_metrics.update({**row, "status": status}, now=self.now(), started=method == "turn/started",
                                       ended=method == "turn/completed") if row["id"] == sender else row for row in rows]
        elif method == "thread/tokenUsage/updated":
            usage = p.get("tokenUsage") or {}
            total = permissions.token_usage(usage.get("total")) or {}
            if "total" in total:
                rows = [{**row, "total_tokens": total["total"]} if row["id"] == sender else row for row in rows]
        elif method == "serverRequest/resolved":
            self._notification(t, method, p)
        if rows != t.progress.get("agents", []):
            t.progress["agents"] = rows
            self._send(t, {"k": "progress", "agents": rows})
        return True

    def _adopt(self, t, child, name):
        if (not isinstance(child, str) or not limits.CHAT_ID.fullmatch(child) or child == t.client.thread
                or child not in t.subtasks and len(t.subtasks) >= codex_progress.AGENTS_MAX):
            return
        t.subtasks[child] = name or t.subtasks.get(child)
        rows = t.progress.get("agents", [])
        if not any(row["id"] == child for row in rows):
            rows = [*rows, {"id": child, "title": name or f"Агент {child[:8]}", "status": "running",
                           "started_at": self.now()}][:codex_progress.AGENTS_MAX]
        elif name:
            rows = [{**row, "title": name} if row["id"] == child else row for row in rows]
        if rows != t.progress.get("agents", []):
            t.progress["agents"] = rows
            self._send(t, {"k": "progress", "agents": rows})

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
            rows = p.get("questions")
            if not isinstance(rows, list) or not rows or any(
                    not isinstance(q, dict) or not isinstance(q.get("id"), str) or not 0 < len(q["id"]) <= 200
                    or not isinstance(q.get("question"), str) or not q["question"] for q in rows) or \
                    len({q["id"] for q in rows}) != len(rows):
                await t.client.rpc.send({"id": frame["id"],
                    "error": {"code": -32602, "message": "Invalid questions"}})
                return
            questions = [{"id": q["id"], "question": q["question"], "header": q.get("header"), "multi": False,
                          "options": q.get("options") or []} for q in rows]
            event = events.bound({"k": "ask", "request_id": rid, "kind": "question", "questions": questions})
        elif method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval",
                        "item/permissions/requestApproval"):
            data = {k: v for k, v in p.items() if k not in ("threadId", "turnId", "itemId")}
            if method == "item/fileChange/requestApproval":
                step = next((s for s in t.feed.steps if s["id"] == p.get("itemId")), None)
                if step:
                    data.update(step["input"])
            allowed = p.get("availableDecisions")
            always = method != "item/permissions/requestApproval" and (allowed is None or "acceptForSession" in allowed)
            event = events.ask_event(rid, {"item/commandExecution/requestApproval": "Shell",
                                          "item/fileChange/requestApproval": "Edit",
                                          "item/permissions/requestApproval": "Permissions"}[method], data, always)
        else:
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
        frame = ask.data["frame"]
        if ask.event["kind"] == "question":
            if decision != "allow" or not isinstance(answers, dict):
                raise Refused("invalid")
            result = {}
            questions = frame["params"]["questions"]
            for q in questions:
                value = answers.get(q["id"])
                if value is None and sum(row["question"] == q["question"] for row in questions) == 1:
                    value = answers.get(q["question"])  # страницы прежней версии
                if not isinstance(value, str) or not value or len(value) > 2000:
                    raise Refused("invalid")
                result[q["id"]] = {"answers": [value]}
            result = {"answers": result}
        elif answers is not None or (decision == "always" and not ask.event.get("always")):
            raise Refused("invalid")
        elif frame["method"] == "item/permissions/requestApproval":
            result = {"permissions": frame["params"]["permissions"] if decision == "allow" else {}, "scope": "turn"}
        else:
            result = {"decision": {"allow": "accept", "always": "acceptForSession", "deny": "decline"}[decision]}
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
