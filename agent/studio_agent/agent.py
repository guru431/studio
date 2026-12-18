"""Просьбы студии (протокол §2.2, §3, §4): проверка полей, открытость сессий (PIN — на машине), исполнение.

Всё блокирующее — в потоке (`asyncio.to_thread`): цикл держит пинги канала."""

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from . import attachments, branches, cli, computer_info, desktop, discovery, events, file_stats, files, github_status, gitinfo, history_images, host, journal, limits, mcp, metadata, mirror, permissions, project_summary, projects, selfcheck, sessions, skills, store, subagents, subscription, visualizations, worktrees
from . import studio_cli
from .errors import Refused
from .software import INSTALLATION, PROGRAMS, Software
from .pin import OpenSessions, PinStore
from .turns import REQUEST_ID, Runner, TurnPolicy

log = logging.getLogger(__name__)

ID = re.compile(r"[0-9a-f]{16}")
ID_MAX = 64  # длиннее — без ответа: такой id не вернуть
SESSION = re.compile(r"[0-9a-f]{32}")
VERSION = re.compile(r"[0-9a-f]{64}")
TURN_TEXT_MAX = 100_000
STEER_RECEIPT_SEC = 1800
STEER_RECEIPTS_MAX = 1000
UNSENT_MAX = 200
PIN_FIELD_MAX = 64
ASK_KINDS = ("permission", "question")  # виды карточек, досылаемых после обрыва (протокол §18)
NAMES = {"codex": "Codex", "opencode": "OpenCode", "deepseek": "DeepSeek Harness",
         "antigravity": "Antigravity", "pi": "Pi Coding Agent"}


def _unavailable(backend) -> str | None:
    """Слова причины недоступности помощника (`DeepSeekRunner.unavailable_message`: Node старше нужного)."""
    message = getattr(backend, "unavailable_message", None)
    return message if isinstance(message, str) else None

# Поля просьбы по op (кроме `open`); вид каждого поля — `Agent._field`.
OPS = {
    "desktop_status": (), "desktop_start": (), "desktop_frame": (), "desktop_input": (),
    "desktop_clipboard": (), "desktop_stop": (),
    "computer_info": (), "terminal_info": (), "self_check": (), "agent_log": (),
    "software_versions": ("refresh",),
    "studio_install": (),
    "software_update": ("software", "installation"),
    "software_update_cancel": (),
    "agent_update": (),
    "agent_update_status": (),
    "agent_update_cancel": (),
    "usage": ("refresh", "model"),
    "usage_reset": ("idempotency_key",),
    "models": (),
    "projects": ("refresh",),
    "project_roots": (),
    "mcp_get": ("project",),
    "mcp_save": ("project",),
    "project_create": ("root", "name"),
    "mirror_identity": ("project",),
    "mirror_candidates": ("name", "repositories"),
    "mirror_scan": ("project", "exclude", "reasons", "patterns"),
    "mirror_destination": ("root", "name", "metadata_only", "exclude", "reasons", "patterns", "revisions"),
    "mirror_read": ("project",),
    "mirror_text": ("root", "name", "path"),
    "mirror_begin": ("root", "name", "ticket"),
    "mirror_chunk": ("ticket",),
    "mirror_apply": ("root", "name", "ticket", "expected", "exclude", "patterns", "revisions"),
    "mirror_abort": ("ticket",),
    "project_summary": ("project", "refresh", "remote", "code_size"),
    "activity": (),
    "chats": ("project", "refresh"),
    "history": ("project", "chat", "before", "limit"),
    "history_image": ("project", "chat", "message_id", "index"),
    "state": ("project", "chat", "model", "effort", "access"),
    "turn": ("project", "chat", "text", "model", "effort", "access"),
    "steer": ("project", "chat", "text"),
    "queue_edit": ("project", "chat", "request_id", "version"),
    "queue_pause": ("project", "chat"),
    "claim": ("project", "chat"),
    "watch": ("project", "chat"),
    "unsent_ack": ("project", "chat"),
    "answer": ("project", "chat", "request_id"),
    "stop": ("project", "chat"),
    "files": ("project", "path"),
    "file_stats": ("project", "path"),
    "file_operation": ("project", "operation", "path", "destination"),
    "file_suggestions": ("project", "query"),
    "file_search": ("project", "path", "query"),
    "file_upload": ("project", "path", "data", "replace"),
    "chat_search": ("project", "query"),
    "chat_search_all": ("query",),
    "chat_fork": ("project", "chat", "message_id"),
    "chat_rename": ("project", "chat", "title"),
    "chat_delete": ("project", "chat"),
    "subagents": ("project", "chat"),
    "subagent_history": ("project", "chat", "request_id"),
    "worktrees": ("project",),
    "worktree_create": ("project", "query"),
    "read": ("project", "path"),
    "read_part": ("project", "path", "offset", "expected"),
    "raw": ("project", "path"),
    "visualization": ("project", "source"),
    "save": ("project", "path", "text", "version"),
    "git": ("project",),
    "git_compare": ("project", "path"),
    "skills": ("project",),
    "skill": ("project", "name", "folder"),
}

# Эти просьбы читают данные, обслуживают обновлятор или меняют только временное состояние.
# Новый op по умолчанию удерживает штатный перезапуск, пока обработчик не закончит работу.
RESTART_SAFE_OPS = frozenset({
    "agent_update", "agent_update_status", "agent_update_cancel", "software_update_cancel",
    "desktop_status", "desktop_frame", "computer_info", "terminal_info", "self_check", "agent_log", "software_versions",
    "usage", "models", "projects", "project_roots", "project_summary", "activity",
    "mcp_get", "chats", "history", "history_image", "state", "watch", "unsent_ack",
    "files", "file_stats", "file_suggestions", "file_search", "chat_search", "chat_search_all", "subagents", "subagent_history",
    "worktrees", "read", "read_part", "raw", "visualization", "git", "git_compare", "mirror_identity", "mirror_candidates",
    "mirror_scan", "mirror_destination", "mirror_read", "mirror_text", "skills", "skill",
})

# Новая операция получает доступ соавтора только после явного включения в контракт.
SHARED_OPS = frozenset({"projects", "activity", "project_summary", "chats", "history", "history_image",
    "state", "turn", "steer", "queue_edit", "queue_pause", "claim", "watch", "unsent_ack", "answer", "stop",
    "files", "file_stats", "file_operation", "file_suggestions", "file_search", "file_upload", "chat_search", "chat_fork",
    "subagents", "subagent_history", "read", "read_part", "raw", "visualization", "save", "git", "skills", "skill"})
# Наблюдатель проекта (`shared_readonly`, 0.47.0): только чтение — без хода, ответов, правки и новых чатов.
SHARED_READ_OPS = SHARED_OPS - {"turn", "steer", "queue_edit", "queue_pause", "claim", "answer", "stop",
                                "file_operation", "file_upload", "chat_fork", "save"}


def read_has_pin(pins: PinStore) -> bool:
    """Задан ли PIN (DPAPI — звать в потоке); `pin.bin` не читается (сброс пароля Windows, порча) — `True`:
    безопасная сторона."""
    try:
        return pins.has_pin
    except (OSError, ValueError) as e:
        log.warning("PIN не читается: %s", type(e).__name__)
        return True


class Agent:
    """Просьбы студии одного моста; `send` ставит канал (`Link`), без него события хода пропадают.

    `has_pin` для `hello` — в памяти: `hello` идёт на цикле канала, а `pin.bin` — DPAPI. Читается при создании (без
    `has_pin` — сразу, ядро читает в потоке и передаёт) и `refresh_pin` — перед каждым новым каналом ядра."""

    def __init__(self, cfg: store.Config, pins: PinStore, runner: Runner, *, now: Callable[[], float] = host.awake_clock(),
                 cc_version: str, models: list[dict], efforts: list[str], has_pin: bool | None = None, codex=None,
                 opencode=None, deepseek=None, antigravity=None, pi=None, wall: Callable[[], float] = time.time):
        self.cfg = cfg
        self.pins = pins
        self.runner = runner
        self.codex = codex
        self.opencode = opencode
        self.deepseek = deepseek
        self.antigravity = antigravity
        self.pi = pi
        self.studio = None
        self.studio_api = studio_cli.Relay(lambda frame: self.send is not None and self.send(frame))
        self.updater = None
        self._software_requests = 0
        self.restart_blocking_requests = 0
        self._restart_safe_requests: set[asyncio.Task] = set()
        self.software = Software(self)
        self.local_exit_pending = False
        self.desktop = desktop.Desktop(cfg.desktop_enabled, now=now)
        self.set_max_turns(cfg.max_turns)
        self.cc_version = cc_version
        self.models = models
        self.efforts = efforts
        # Проба каталога Claude Code по просьбе `models` (`claude_models`, 0.47.0): ставит ядро (`Controller`), итог —
        # получен ли набор; без неё (тесты, консоль) просьба — `unsupported`.
        self.claude_probe: Callable[[], Awaitable[bool]] | None = None
        self.has_pin = read_has_pin(pins) if has_pin is None else has_pin
        self.open = OpenSessions(now)
        self.send: Callable[[dict], None] | None = None
        self.on_pin_locked: Callable[[], None] | None = None  # PIN заблокировала эта проверка (трей — «Снять блок»)
        self._open_lock = asyncio.Lock()
        self._usage = subscription.UsageCache(now=now)
        self._claude_reset_lock = asyncio.Lock()
        self._file_stats_lock = asyncio.Lock()
        self._state_slots = asyncio.Semaphore(2)
        self._files_lock = asyncio.Lock()
        self._incoming = {}
        self._mirrors = mirror.Transfers()
        self._search_lock = asyncio.Lock()
        self._grep_lock = asyncio.Lock()
        self._forking = {}
        self._file_index = discovery.FileIndex()
        self._catalog = projects.Catalog(now=now)
        self._metadata = metadata.Cache(now=now)
        self._size_save_lock = asyncio.Lock()
        self._wall = wall
        self._histories = metadata.HistoryIndex()
        self._link = 0  # поколение канала (`new_link`): открытие, начатое прежним каналом, сессию не открывает
        self._now = now
        self._steer_receipts: dict[tuple, tuple[float, asyncio.Future]] = {}
        self._unsent: dict[tuple[str, str, int, str], dict] = {}
        self._missed: dict[str, dict] = {}  # chat → конец хода, не ушедший в канал (протокол §18); только память
        self._sending: dict[str, dict] = {}  # последний кадр досылки: вернётся в `_missed`, если не уйдёт
        self._asks: dict[str, dict] = {}  # chat → открытая карточка, возникшая без канала (§18, `welcome.pending_asks`)
        self._sending_asks: dict[str, dict] = {}  # карточки последнего кадра досылки

    def set_max_turns(self, value: int) -> None:
        """Общий предел и пределы помощников меняются вместе, уже идущие задания продолжаются."""
        self.cfg.max_turns = value
        for backend in self.backends.values():
            if backend is not None:
                backend.max_turns = value

    def hello(self) -> dict:
        """Знакомство; к диску не обращается."""
        from . import VERSION as agent_version

        hello = {"t": "hello", "v": 1, "cc_version": self.cc_version, "projects_root": self.cfg.projects_root,
                 "agent_version": agent_version, "platform": host.platform_id(), "agent_update": self.updater is not None,
                 "has_pin": self.has_pin, "models": self.models, "efforts": self.efforts, "images": True,
                 "chat_state": True, "chat_control": True, "attachments": True, "large_attachments": True, "project_activity": True, "mcp": True,
                 "subscription_usage": True, "usage_reset": True, "claude_usage_reset": True, "opencode_usage": True, "opencode_features": True, "project_summary": True, "file_stats": True, "file_operations": True,
                 "file_suggestions": True, "chat_search": True, "chat_search_all": True, "queue_edit": True, "steer_receipts": True,
                 "unsent_recovery": True,
                 "chat_fork": True, "subagents": True, "worktrees": True, "project_create": True, "project_mirror": True, "pin_timeout": True,
                 "git_compare": True, "file_upload": True, "file_upload_parts": True, "file_search": True, "file_read_parts": True,
                 "account_disabled": True,  # 4403 — учётка отключена: ходы прочь, переподключение с паузами (`link`)
                 "project_mirror_discovery": True, "mirror_exclude": True, "mirror_groups": True,
                 "mirror_file_revisions": True, "mirror_exclude_patterns": True,
                 "computer_info": True, "software_versions": True, "software_update_all": True,
                 "software_installations": True,
                 "self_check": True, "agent_log": True,
                 "desktop": self.desktop.capable, "metadata_cache": True, "visualizations": True,
                 "passive_requests": True, "history_images": True, "project_sharing": True, "completions": True,
                 "visualization_scope": True, "visualization_images": True, "agent_update_cancel": self.updater is not None,
                 "codex_models": True, "opencode_models": self.opencode is not None,
                 "deepseek_models": self.deepseek is not None, "deepseek_usage": True,
                 "open_asks": True,  # 0.47.0: все открытые карточки — при каждом новом канале (§18)
                 "answer_takeover": True,  # 0.47.0: ответ на карточку из чужого окна, если владельца не смотрят (§25)
                 "chat_manage": True,  # 0.47.0: переименовать и удалить сессию (§25)
                 "claude_models": self.claude_probe is not None, "claude_installed": self.runner.cli_path is not None,
                 "skills": True,  # 0.48.0: навыки проекта, просьбы `skills` и `skill` (§26)
                 "limits": {"images": limits.IMAGE_COUNT, "attachments": limits.ATTACHMENT_COUNT}}  # 0.48.0 (§26)
        if host.platform_id() == "linux":
            hello["terminal"] = True
        if self.studio is not None:
            hello["studio_install"] = self.studio.state
        if defaults := cli.DEFAULTS.get(str(self.cfg.projects_root)):
            hello["defaults"] = defaults
        for name in NAMES:
            backend = self.backends[name]
            if backend is not None:
                if name in ("antigravity", "pi"):
                    hello[name + "_models"] = True
                if backend.catalog is not None:
                    hello[name] = backend.catalog
        if self.antigravity is not None:
            hello["antigravity_usage"] = True
        return hello

    async def refresh_pin(self) -> None:
        """`has_pin` заново из `pin.bin` (в потоке): PIN сменили на машине — студия узнает в следующем `hello`."""
        self.has_pin = await asyncio.to_thread(read_has_pin, self.pins)

    def set_models(self, models: list[dict], efforts: list[str]) -> None:
        self.models, self.efforts = models, efforts

    def close_session(self, session: str) -> None:
        self.open.close(session)
        self.desktop.revoke(session)
        self.cancel_uploads(session)

    def cancel_uploads(self, session=None):
        for key in list(self._incoming):
            if session is None or key[0] == session:
                incoming, timer = self._incoming.pop(key)
                timer.cancel()
                incoming.close()

    def new_link(self, *, reconnect: bool = False) -> None:
        """Сменить поколение канала; переподключение сохраняет отметки PIN без продления срока.
        Явная настройка сбрасывает доступ, незавершённые проверки прежнего канала всегда отменяются."""
        self._link += 1
        if reconnect:
            self.desktop.disconnect()
        else:
            self.desktop.revoke()
            self.cancel_uploads()
            self.open.clear()
            self._metadata.invalidate()
            self._histories.clear()
            self._unsent.clear()
            self._steer_receipts.clear()

    def emit(self, frame: dict) -> None:
        """Событие хода — в канал, если он есть; иначе пропадает (вернувшись, студия просит `watch`)."""
        self._remember_done(frame)
        if self.send is None or self.send(frame) is False:
            self.missed(frame)

    def _remember_done(self, frame) -> None:
        event = frame.get("e", {})
        if event.get("k") == "done":
            self._metadata.invalidate(frame.get("project"))
            self._histories.clear()
            for item in event.get("unsent", ()):
                if (actor := item.get("actor")) is not None:
                    self._unsent[(frame["project"], frame["chat"], actor, item["id"])] = {
                        k: item[k] for k in ("text", "input_text", "version", "uncertain", "attachments") if k in item}

    def missed(self, frame) -> None:
        """Кадр не ушёл в канал: конец хода запоминается для досылки после `welcome` (`completions`), по одному на
        чат, не больше `limits.COMPLETIONS_MAX`; так же — открытая карточка (`ask`): последняя на чат, пока её не
        закрыл `asked` или конец хода. Прочие кадры пропадают, как раньше."""
        if isinstance(frame, dict) and frame.get("t") == "completions":
            # Кадр досылки не ушёл: его завершения (с прежним временем) — старше запомненных после него; карточки —
            # если чат с тех пор не дал новой карточки или конца хода.
            done = [i for i in frame["items"] if i["status"] not in ASK_KINDS]
            older = {i["chat"]: self._sending.get(i["chat"], {**i, "at": self._now() - i["ago"]})
                     for i in done if i["chat"] not in self._missed}
            self._missed = {**older, **self._missed}
            # Уже известные студии карточки (`known`) не возвращаются: следующий канал соберёт их у ходов заново.
            asks = {i["chat"]: self._sending_asks.get(i["chat"], {**i, "at": self._now() - i["ago"]})
                    for i in frame["items"] if i["status"] in ASK_KINDS and not i.get("known")
                    and i["chat"] not in self._missed and i["chat"] not in self._asks}
            self._asks = {**asks, **self._asks}
        else:
            e = frame.get("e") if isinstance(frame, dict) and frame.get("t") == "ev" else None
            if not isinstance(e, dict) or e.get("k") not in ("ask", "asked", "done"):
                return
            chat = frame["chat"]
            if e.get("k") == "asked":
                if self._asks.get(chat, {}).get("request_id") == e.get("request_id"):
                    del self._asks[chat]
                return
            place = {"project": frame["project"], "chat": chat,
                     **({"project_name": frame["project_name"]} if "project_name" in frame else {}), "at": self._now()}
            if e.get("k") == "ask" and e.get("kind") in ASK_KINDS:
                self._asks.pop(chat, None)
                self._asks[chat] = {**place, "status": e["kind"], "request_id": e.get("request_id")}
                while len(self._asks) > limits.COMPLETIONS_MAX:
                    self._asks.pop(next(iter(self._asks)))
                return
            if e.get("k") != "done" or e.get("status") not in ("done", "stopped", "error"):
                return
            self._asks.pop(chat, None)
            self._missed.pop(chat, None)
            self._missed[chat] = {"project": frame["project"], "chat": chat, "status": e["status"],
                                  **({"project_name": frame["project_name"]} if "project_name" in frame else {}),
                                  **({"turn": frame["turn"]} if isinstance(frame.get("turn"), str) else {}),
                                  "at": place["at"]}
        while len(self._missed) > limits.COMPLETIONS_MAX:
            self._missed.pop(next(iter(self._missed)))

    def completions(self, *, asks: bool = False, open_asks: bool = False, turns: bool = False) -> dict | None:
        """Кадр досылки завершений (и забыть их) или `None`, если досылать нечего. `asks` — студия принимает и
        открытые карточки (`welcome.pending_asks`); иначе они отбрасываются: прежняя студия отбила бы весь кадр.
        `open_asks` (`welcome.open_asks`) — ещё и все прочие открытые карточки ходов с `known: true` (о них студия
        уже слала push, но после перезапуска службы их не помнит), у всех карточек — `request_id`.

        Студия отбрасывает кадр длиннее `limits.COMPLETIONS_MAX` целиком: карточки (ждут ответа) — первыми, концы
        ходов — на остаток места, самые старые сверх него забываются."""
        pending = self._asks if asks or open_asks else {}
        self._sending_asks, self._asks = pending, {}
        fresh = {(item["chat"], item.get("request_id")) for item in pending.values()}
        known = [item for item in self._open_asks() if (item["chat"], item["request_id"]) not in fresh] if open_asks else []
        if not self._missed and not pending and not known:
            return None
        now = self._now()
        hidden = ("at",) if open_asks else ("at", "request_id")
        if not turns:
            hidden += ("turn",)
        room = max(0, limits.COMPLETIONS_MAX - len(pending))
        missed = dict(list(self._missed.items())[len(self._missed) - room:]) if len(self._missed) > room else self._missed
        if len(missed) < len(self._missed):
            log.info("досылка: забыто старых завершений %d", len(self._missed) - len(missed))
        items = [{**{k: v for k, v in item.items() if k not in hidden and v is not None}, "ago": max(0, int(now - item["at"]))}
                 for item in (*missed.values(), *pending.values())]
        items += [{**item, "known": True, "ago": 0} for item in known][:max(0, limits.COMPLETIONS_MAX - len(items))]
        self._sending, self._missed = missed, {}
        return {"t": "completions", "items": items}

    def _open_asks(self) -> list[dict]:
        return [item for backend in self.backends.values() if backend is not None
                for item in backend.open_asks()]

    # --- просьба ---

    async def handle(self, frame: dict) -> list[dict]:
        """Кадр `req` → `[res, *после]`; `id`, который не вернуть, — без ответа."""
        rid = frame.get("id") if isinstance(frame, dict) else None
        if not (isinstance(rid, str) and len(rid) <= ID_MAX):
            log.warning("просьба без id")
            return []
        op = frame.get("op")
        name = op if isinstance(op, str) and (op == "open" or op in OPS) else "?"
        after: list[dict] = []
        tracked = name in OPS and not name.startswith('software_')
        blocks_restart = name != "?" and name not in RESTART_SAFE_OPS
        read_task = asyncio.current_task() if name in RESTART_SAFE_OPS else None
        if tracked:
            self._software_requests += 1
        if blocks_restart:
            self.restart_blocking_requests += 1
        if read_task is not None:
            self._restart_safe_requests.add(read_task)
        try:
            data = await self._dispatch(frame, name, after)
            res = {"t": "res", "id": rid, "ok": True, "data": data}
        except Refused as e:
            log.info("просьба %s: %s%s", name, e.code, f" ({e.extra['left']})" if "left" in e.extra else "")
            res = {"t": "res", "id": rid, "ok": False, "code": e.code, "message": e.message[:limits.MESSAGE_MAX],
                   **e.extra}
        except Exception as e:
            log.warning("просьба %s: %s", name, type(e).__name__)
            return [_error(rid)]
        finally:
            if tracked:
                self._software_requests -= 1
            if blocks_restart:
                self.restart_blocking_requests -= 1
            if read_task is not None:
                self._restart_safe_requests.discard(read_task)
        try:
            res = events.ready(res)  # кодируется один раз: писатель канала шлёт готовую строку
        except ValueError as e:
            log.warning("просьба %s: ответ не кодируется: %s", name, type(e).__name__)
            return [_error(rid)]
        size = len(res.text)
        if size > limits.FRAME_MAX:
            log.warning("просьба %s: ответ %d байт больше предела", name, size)
            return [{"t": "res", "id": rid, "ok": False, "code": "too_large", "message": "ответ больше предела канала"}]
        return [res, *after]

    async def cancel_reads_for_exit(self) -> None:
        pending = self._restart_safe_requests.copy()
        for task in pending:
            task.cancel()
        if pending:
            # Даём обработчикам закрыть временные ресурсы без нового бессрочного ожидания.
            await asyncio.wait(pending, timeout=2)

    async def _dispatch(self, frame: dict, op: str, after: list[dict]) -> dict:
        if not ID.fullmatch(frame["id"]):
            raise Refused("invalid")
        session = frame.get("session")
        if not (isinstance(session, str) and SESSION.fullmatch(session)):
            raise Refused("invalid")
        idle_sec = frame.get("idle_sec", limits.OPEN_IDLE_SEC)
        if type(idle_sec) is not int or not 60 <= idle_sec <= 604800:
            raise Refused("invalid")
        # Фоновая просьба студии (опрос, не действие владельца) проверяет срок PIN, но не продлевает его.
        passive = frame.get("passive", False)
        if type(passive) is not bool:
            raise Refused("invalid")
        scope = frame.get("shared_projects")
        if scope is not None:
            if (not isinstance(scope, list) or not 1 <= len(scope) <= 1000
                    or any(not isinstance(p, str) or not ID.fullmatch(p) for p in scope)):
                raise Refused("invalid")
            # Разрешение выдаёт аутентифицированный сервер на каждую просьбу. PIN компьютера не открываем.
            if op not in SHARED_OPS or (op not in ("projects", "activity") and
                    ("project" not in OPS[op] or frame.get("project") not in scope)):
                raise Refused("closed")
        readonly = frame.get("shared_readonly", False)
        if type(readonly) is not bool:
            raise Refused("invalid")
        if readonly and (scope is None or op not in SHARED_READ_OPS):
            raise Refused("closed")
        if self.local_exit_pending and op not in RESTART_SAFE_OPS and op not in ("mirror_chunk", "mirror_apply", "mirror_abort"):
            raise Refused("busy", "Мост завершает работу по выбору на компьютере")
        if (self.updater is not None and self.updater.state == "restarting"
                and op not in ("agent_update_status", "agent_update_cancel")):
            raise Refused("busy", "Мост обновляется — дождитесь перезапуска")
        if op == "open":
            return await self._open(session, frame.get("pin"), idle_sec, passive=passive)
        if scope is None and not self.open.alive(session, idle_sec):
            raise Refused("closed")
        if op not in OPS:
            raise Refused("invalid")
        if self.software.busy and (op in ('turn', 'chat_fork', 'agent_update', 'mirror_begin') or
                self.software.state == 'updating' and op not in (
                    'computer_info', 'terminal_info', 'self_check', 'agent_log', 'software_versions', 'software_update', 'software_update_cancel',
                    'agent_update_status', 'agent_update_cancel') and not op.startswith('desktop_')):
            raise Refused('busy', 'Обновление программы — дождитесь завершения')
        if self.updater is not None and self.updater.busy and op in (
                "turn", "save", "file_operation", "file_upload", "worktree_create", "project_create", "chat_fork", "desktop_start",
                "mcp_save", "usage_reset", "mirror_begin", "studio_install"):
            raise Refused("busy", "Мост обновляется — дождитесь перезапуска")
        if frame.get("window") is not None and not (
                isinstance(frame["window"], str) and SESSION.fullmatch(frame["window"])):
            raise Refused("invalid")
        if (actor := frame.get("actor")) is not None and (type(actor) is not int or actor <= 0):
            raise Refused("invalid")
        engine = frame.get("engine", "claude")
        if scope is not None and op in ("state", "turn") and frame.get("access") == "danger-full-access":
            raise Refused("closed")
        if not isinstance(engine, str) or engine not in self.backends:
            raise Refused("invalid")
        if (engine in ("antigravity", "pi") and op in ("subagents", "subagent_history")
                or engine == "pi" and op == "usage"):
            raise Refused("unsupported")
        if op == "usage_reset" and frame.get("engine") not in ("claude", "codex"):
            raise Refused("invalid")
        if op == "models" and engine == "claude" and self.claude_probe is None:
            raise Refused("unsupported")
        backend = self._runner(frame)
        if engine == "studio" and (backend.cli_path is None or op in ("models", "usage", "mcp_get", "mcp_save")):
            raise Refused("unsupported", "Studio CLI не установлен или операция недоступна")
        if engine not in ("claude", "studio") and (backend is None or (backend.catalog is None and op != "models")):
            raise Refused("unsupported", _unavailable(backend) or f"{NAMES[engine]} не найден на компьютере")
        if engine in ("antigravity", "pi"):
            features = (backend.catalog or {}).get("features", ())
            if op in ("mcp_get", "mcp_save") and "mcp" not in features:
                raise Refused("unsupported")
            if frame.get("access") not in (None, "default") and "rights" not in features:
                raise Refused("unsupported")
            if scope is not None and frame.get("access") == "danger-full-access":
                raise Refused("closed")
        for name in OPS[op]:
            if name == "access" and not permissions.valid(engine, frame.get(name)):
                raise Refused("invalid")
            if name in ("model", "effort") and engine == "studio":
                continue  # сверяются с полученным профилем при входе в scope
            if name in ("model", "effort") and engine != "claude":
                value = frame.get(name)
                allowed = {m["id"] for m in backend.models} if name == "model" else backend.efforts
                if value is not None and (not isinstance(value, str) or value not in allowed):
                    raise Refused("invalid")
            elif not self._field(op, name, frame.get(name)):
                raise Refused("invalid")
        if op in ('state', 'turn'):
            mode, directories = frame.get('agent_mode'), frame.get('additional_directories')
            if (engine not in ('opencode', 'antigravity') and (mode is not None or directories is not None)
                    or engine == 'antigravity' and (mode is not None and "modes" not in features
                                                   or directories is not None and "directories" not in features)
                    or mode is not None and not (isinstance(mode, str) and 0 < len(mode) <= 100 and not any(ord(c) < 32 for c in mode))
                    or directories is not None and (scope is not None or not isinstance(directories, list) or len(directories) > 8
                        or any(not isinstance(p, str) or not 1 <= len(p) <= 1024 or any(ord(c) < 32 or c in '*?' for c in p)
                               or not Path(p).is_absolute() for p in directories))):
                raise Refused('invalid')
        if op.startswith("desktop_"):
            self._desktop_fields(op, frame)
        if op == "mcp_save":
            mcp.validate(frame.get("config"), engine)
        with (store.choice_project(frame.get("project"), scope is not None),
              studio_cli.scope(backend, self.studio_api, frame) if engine == "studio" else contextlib.nullcontext()):
            # Продлевает только принятая просьба владельца: неизвестные и отклонённые по виду — нет.
            if op.startswith("desktop_"):
                result = await self._desktop_request(op, frame)
            elif op == "state" or (op == "subagents" and engine == "opencode"):
                # Состояние и список подагентов могут поднимать процесс CLI. Повторный опрос делит результат.
                key = (frame["project"], op, engine, frame["chat"], session, bool(scope),
                       frame.get("model"), frame.get("effort"), frame.get("access"), frame.get("agent_mode"),
                       tuple(frame.get("additional_directories") or ()))
                async def load():
                    if self._state_slots.locked():
                        raise Refused("busy")
                    async with self._state_slots:
                        return await getattr(self, "_op_" + op)(frame, after)
                result = await self._metadata.get(key, load, ttl=3, refresh=engine == "studio" or bool(frame.get("refresh")))
                if op == "state":
                    saved = await asyncio.to_thread(backend.choices.details, frame["chat"])
                    result = {**result, **{k: saved[k] for k in ("turn_ms", "session_ms")
                                         if type(saved.get(k)) is int and saved[k] >= 0}}
            else:
                result = await getattr(self, "_op_" + op)(frame, after)
            if not passive and scope is None:
                self.open.touch(session, idle_sec)
        if scope is not None and op in ("projects", "activity"):
            key = "pid" if op == "projects" else "project"
            result = {**result, "items": [{k: v for k, v in i.items() if k != "dir"}
                                          for i in result.get("items", []) if i.get(key) in scope]}
        if op in ("turn", "save", "file_operation", "file_upload", "worktree_create", "chat_fork", "chat_rename",
                  "chat_delete"):
            self._metadata.invalidate(frame.get("project"))
        return result

    @staticmethod
    def _desktop_fields(op, frame):
        fields = {"desktop_status": set(), "desktop_start": set(), "desktop_stop": {"control"},
                  "desktop_frame": {"control", "monitor"}, "desktop_input": {"control", "events"},
                  "desktop_clipboard": {"control", "text"}}[op]
        common = {"t", "id", "op", "session", "idle_sec", "passive"}
        supplied = set(frame) - common
        if op == "desktop_frame":
            supplied.discard("max_edge")
        if supplied != fields:
            raise Refused("invalid")
        control = frame.get("control")
        if "control" in fields and not (isinstance(control, str) and desktop.CONTROL.fullmatch(control)):
            raise Refused("invalid")

    async def _desktop_request(self, op, frame):
        """Поля проверены `_desktop_fields` до продления срока PIN."""
        control = frame.get("control")
        session = frame["session"]
        if op == "desktop_status":
            return self.desktop.status()
        if op == "desktop_start":
            return await self.desktop.start(session)
        if op == "desktop_stop":
            return self.desktop.stop(session, control)
        if op == "desktop_frame":
            monitor = frame["monitor"]
            if type(monitor) is not int or not 0 <= monitor < 32:
                raise Refused("invalid")
            return await self.desktop.frame(session, control, monitor, frame.get("max_edge", 1600))
        if op == "desktop_input":
            return await self.desktop.input(session, control, frame["events"])
        return await self.desktop.clipboard(session, control, frame["text"])

    async def _op_agent_update(self, frame, after):
        if self.updater is None:
            raise Refused("unsupported")
        return self.updater.start(frame)

    async def _op_models(self, frame, after):
        engine = frame.get("engine", "claude")
        if engine == "claude":
            # Каталог Claude Code сразу, без нового канала: ответ несёт набор, студия заменяет им свой из `hello`.
            async with asyncio.timeout(24):
                if not await self.claude_probe():
                    raise Refused("busy", "Не удалось обновить модели Claude Code — повторите позже")
            return {"claude": {"models": self.models, "efforts": self.efforts}}
        backend = self._runner(frame)
        async with asyncio.timeout(24):
            if not await backend.probe(self.cfg.projects_root):
                if message := _unavailable(backend):
                    raise Refused("unsupported", message)
                raise Refused("busy", f"Не удалось обновить модели {NAMES[engine]} — повторите позже")
        return {engine: backend.catalog}

    async def _op_computer_info(self, frame, after):
        return await asyncio.to_thread(computer_info.read, list(self.cfg.projects_roots))

    async def _op_self_check(self, frame, after):
        """Канал есть — просьба пришла по нему; окно моста передаёт своё состояние канала (`Controller.self_check`)."""
        return await selfcheck.run(self, self.pins.path.parent, "online", wall=self._wall)

    async def _op_agent_log(self, frame, after):
        return {"lines": await asyncio.to_thread(journal.tail, self.pins.path.parent)}

    async def _op_terminal_info(self, frame, after):
        from . import linux_terminal
        if host.platform_id() != 'linux':
            raise Refused('unsupported')
        try:
            return await asyncio.to_thread(linux_terminal.read, self.pins.path.parent)
        except (OSError, ValueError, RecursionError):
            raise Refused('invalid', 'Проверьте настройки SSH и веб-консоли в меню моста') from None

    async def _op_studio_install(self, frame, after):
        if self.studio is None or frame.get("studio_allowed") is not True:
            raise Refused("unsupported")
        return self.studio.start()

    async def _op_software_versions(self, frame, after):
        return await self.software.read(frame.get('refresh', False))

    async def _op_software_update(self, frame, after):
        return self.software.start(frame['software'], frame.get('installation'))

    async def _op_software_update_cancel(self, frame, after):
        return self.software.cancel()

    async def _op_agent_update_status(self, frame, after):
        if self.updater is None:
            raise Refused("unsupported")
        return self.updater.status()

    async def _op_agent_update_cancel(self, frame, after):
        if self.updater is None:
            raise Refused("unsupported")
        return self.updater.cancel()

    def _field(self, op: str, name: str, value) -> bool:
        """Вид поля до исполнения; путь — как `files.resolve`, без диска."""
        if name == "repositories":
            return mirror.valid_repositories(value)
        if name == "exclude":
            return value is None or mirror.valid_exclude(value)
        if name == "patterns":
            return value is None or mirror.valid_patterns(value)
        if name == "ticket":
            return isinstance(value, str) and SESSION.fullmatch(value) is not None
        if name == "expected":
            return (value is None and op == "read_part"
                    or isinstance(value, str) and VERSION.fullmatch(value) is not None)
        if name == "offset" and op == "read_part":
            return type(value) is int and 0 <= value <= limits.FILE_PREVIEW_MAX
        if name == "idempotency_key":
            return isinstance(value, str) and limits.CHAT_ID.fullmatch(value) is not None
        if name == 'software':
            return value in (*PROGRAMS, 'all')
        if name == 'installation':
            return value is None or isinstance(value, str) and INSTALLATION.fullmatch(value) is not None
        if name == "source":
            return visualizations.valid_source(value)
        if name == "operation":
            return value in ("create_file", "create_dir", "move", "delete")
        if name == "destination" and value is None:
            return True
        if name == "data":  # байты `file_upload` base64: предел до раскодирования, остальное — files.upload
            return isinstance(value, str) and len(value) <= (limits.RAW_MAX + 2) // 3 * 4
        if name == "replace":
            return type(value) is bool
        if name in ("refresh", "remote", "code_size", "metadata_only", "reasons", "revisions"):
            return value is None or type(value) is bool
        if name == "query":
            return isinstance(value, str) and len(value) <= 200 and not any(ord(c) < 32 for c in value)
        if name == "title":
            return (isinstance(value, str) and 0 < len(value) <= sessions.TITLE_MAX and value == value.strip()
                    and not any(ord(c) < 32 for c in value))
        if name == "message_id":
            return (value is None and op == "chat_fork" or isinstance(value, str)
                    and 1 <= len(value) <= 100 and not any(ord(c) < 32 for c in value))
        if name == "index":
            return type(value) is int and 0 <= value < history_images.COUNT
        if name == "name":
            if op == "skill":
                return isinstance(value, str) and skills.NAME.fullmatch(value) is not None
            return projects.valid_name(value)
        if name == "folder":
            return value in skills.FOLDERS
        if name in ("project", "root"):
            return isinstance(value, str) and ID.fullmatch(value) is not None
        if name == "chat":
            return isinstance(value, str) and limits.CHAT_ID.fullmatch(value) is not None
        if name == "before":
            return value is None or (type(value) is int and value >= 0)
        if name == "limit":
            return type(value) is int and 1 <= value <= 100
        if name == "text":  # текст файла `save` — предел байтов сверяет files.save_text
            return isinstance(value, str) and (op == "save" or len(value) <= TURN_TEXT_MAX)
        if name == "model":
            return value is None or value in {m["id"] for m in self.models}
        if name == "effort":
            return value is None or value in self.efforts
        if name == "access":
            return value is None or isinstance(value, str) and value in (
                *permissions.CLAUDE, *permissions.CODEX, *permissions.OPENCODE, *permissions.DEEPSEEK)
        if name == "version":
            if op == "queue_edit":
                return type(value) is int and value >= 1
            return isinstance(value, str) and VERSION.fullmatch(value) is not None
        if name == "request_id":
            return isinstance(value, str) and REQUEST_ID.fullmatch(value) is not None
        if name in ("path", "destination"):
            try:
                files._parts(value)
            except Refused:
                return False
            return True
        raise AssertionError(name)

    async def _open(self, session: str, pin, idle_sec: int = limits.OPEN_IDLE_SEC, *, passive: bool = False) -> dict:
        """Порядок — Ruling 4: без PIN — открыть; `null` открытой — продлить (фоновая — только проверить); блок;
        `null` — нужен PIN; проверка.

        Пока шла проверка, пришёл новый канал (`new_link`) — сессия не открывается, `closed`:
        поздняя проверка прежнего канала не должна давать доступ по новому (протокол §3)."""
        if not (pin is None or (isinstance(pin, str) and len(pin) <= PIN_FIELD_MAX)):
            raise Refused("invalid")
        link = self._link
        async with self._open_lock:
            has_pin, locked = await asyncio.to_thread(lambda: (self.pins.has_pin, self.pins.locked))
            if not has_pin:
                self._open_now(session, link)
                return {}
            if pin is None and (self.open.alive(session, idle_sec) if passive else self.open.touch(session, idle_sec)):
                return {}
            if locked:
                raise Refused("pin_locked")
            if pin is None:
                raise Refused("pin_needed")
            code, left = await asyncio.to_thread(self.pins.check, pin)
            if code == "pin":
                raise Refused("pin", left=left)
            if code == "pin_locked":
                if self.on_pin_locked is not None:
                    self.on_pin_locked()
                raise Refused("pin_locked")
            self._open_now(session, link)
            return {}

    def _open_now(self, session: str, link: int) -> None:
        if link != self._link:
            log.info("открытие: канал сменился")
            raise Refused("closed")
        self.open.open(session)

    async def _project(self, frame: dict):
        return await asyncio.to_thread(self._catalog.find, self.cfg, frame["project"])

    # --- op ---

    async def _op_projects(self, frame, after):
        def listed():
            return self._catalog.snapshot(self.cfg, refresh=bool(frame.get("refresh")), sizes=store.read_code_sizes())
        return await asyncio.to_thread(listed)

    async def _op_project_roots(self, frame, after):
        return {"items": await asyncio.to_thread(projects.list_roots, self.cfg)}

    async def _op_mirror_identity(self, frame, after):
        return await asyncio.to_thread(mirror.identity, self.cfg, await self._project(frame))

    async def _op_mirror_candidates(self, frame, after):
        return await asyncio.to_thread(mirror.candidates, self.cfg, frame["name"], frame["repositories"])

    async def _op_mirror_scan(self, frame, after):
        return await asyncio.to_thread(mirror.scan, await self._project(frame), frame.get("exclude") or (),
                                       frame.get("reasons") is True, patterns=frame.get("patterns") or ())

    async def _op_mirror_destination(self, frame, after):
        return await asyncio.to_thread(mirror.destination, self.cfg, frame["root"], frame["name"],
                                       metadata_only=frame.get("metadata_only"), exclude=frame.get("exclude") or (),
                                       reasons=frame.get("reasons") is True, patterns=frame.get("patterns") or (),
                                       revisions=frame.get("revisions") is True)

    async def _op_mirror_read(self, frame, after):
        return await asyncio.to_thread(mirror.read, await self._project(frame), frame.get("reads"))

    async def _op_mirror_text(self, frame, after):
        def read():
            path = mirror.target(self.cfg, frame["root"], frame["name"])
            return files.read_text(path, frame["path"])
        return await asyncio.to_thread(read)

    async def _mirror_transfer(self, frame, after):
        async with self._files_lock:
            return await asyncio.to_thread(self._mirrors.run, frame["op"], frame, self.cfg)

    _op_mirror_begin = _op_mirror_chunk = _op_mirror_apply = _op_mirror_abort = _mirror_transfer

    @property
    def mirror_active(self):
        return self._mirrors.active

    async def _op_mcp_get(self, frame, after):
        project = await self._project(frame)
        return await asyncio.to_thread(lambda: mcp.load(store.home(), project, frame.get("engine", "claude")))

    async def _op_mcp_save(self, frame, after):
        project = await self._project(frame)
        await asyncio.to_thread(lambda: mcp.save(store.home(), project, frame.get("engine", "claude"), frame["config"]))
        return {}

    async def _op_project_create(self, frame, after):
        return await asyncio.to_thread(self._catalog.create, self.cfg, frame["root"], frame["name"])

    async def _op_project_summary(self, frame, after):
        project = await self._project(frame)
        pid = frame["project"]
        data = dict(await self._metadata.get((pid, "summary"),
            lambda: asyncio.to_thread(project_summary.read, project, local=True, now=self._wall), ttl=20,
            refresh=bool(frame.get("refresh"))))
        if frame.get("code_size"):
            size_key = projects.code_size_key(project)
            key = (pid, "code_size", size_key)
            async def measure():
                return {"code_bytes": await asyncio.to_thread(project_summary.code_bytes, project),
                        "code_size_version": limits.CODE_SIZE_VERSION}

            measured = await self._metadata.get(key, measure, ttl=300, refresh=bool(frame.get("refresh")))
            if measured["code_bytes"] is not None:
                async with self._size_save_lock:
                    if self._metadata.peek(key) is measured:
                        await asyncio.to_thread(store.remember_code_size, size_key, measured["code_bytes"])
            data.update(measured)
        remote = data.pop("_github", None)
        if remote:
            branch, head, repo = remote
            key = (pid, "github", branch, head, repo)

            async def read_remote():
                value = await asyncio.to_thread(github_status.read, project, branch, head, repo=repo)
                return {"value": value, "checked_at": self._wall()}

            if frame.get("remote"):
                cached = await self._metadata.get(key, read_remote, ttl=300,
                    refresh=bool(frame.get("refresh")) or key in self._metadata.pending)
            else:
                cached = None if frame.get("refresh") else self._metadata.peek(key)
                if cached is None:
                    self._metadata.start(key, read_remote, ttl=300)
            data["github"] = cached["value"] if cached else dict(github_status.UNKNOWN)
            data["github_pending"] = cached is None
            data["github_checked_at"] = cached['checked_at'] if cached else None
        return data

    async def _op_file_suggestions(self, frame, after):
        return await self._file_index.read(await self._project(frame), frame["query"])

    async def _op_worktrees(self, frame, after):
        return await asyncio.to_thread(worktrees.list_worktrees, await self._project(frame), self.cfg)

    async def _op_worktree_create(self, frame, after):
        return await asyncio.to_thread(worktrees.create, await self._project(frame), self.cfg, frame["query"])

    async def _op_chat_fork(self, frame, after):
        engine = frame.get("engine", "claude")
        runner = self._runner(frame)
        if engine == "deepseek" or (engine in ("antigravity", "pi") and
                ("fork_point" if frame.get("message_id") else "fork") not in (runner.catalog or {}).get("features", ())):
            raise Refused("unsupported")
        project = await self._project(frame)
        key = (frame.get("engine", "claude"), frame["chat"])
        if key in self._forking or runner._turn(frame["project"], frame["chat"]) is not None:
            raise Refused("running", "Дождитесь завершения задания перед ветвлением")
        async def fork():
            saved = await asyncio.to_thread(runner.choices.details, frame["chat"])
            policy = TurnPolicy(shared=frame.get("shared_projects") is not None)
            policy.check(saved.get("access"), saved.get("additional_directories"))
            options = {"shared": True} if policy.shared and engine in ("opencode", "antigravity") else {}
            if engine not in ("claude", "studio"):
                result = await runner.fork_chat(project, frame["chat"], frame.get("message_id"), **options)
            else:
                result = await asyncio.to_thread(branches.claude, project, frame["chat"], frame.get("message_id"))
            copied = {key: value for key, value in saved.items() if key in ("model", "effort", "access", 'agent_mode', 'additional_directories')}
            if engine == "claude" and not copied.get("model"):
                copied["model"] = await asyncio.to_thread(sessions.last_model, project, frame["chat"])
            await asyncio.to_thread(runner.choices.update, result["chat"], **copied)
            return {**result, "engine": engine}
        # Отмена HTTP-запроса не отменяет копирование в потоке и не освобождает исходный чат раньше времени.
        task = asyncio.create_task(fork())
        self._forking[key] = task
        def finished(done):
            self._forking.pop(key, None)
            if not done.cancelled():
                done.exception()
        task.add_done_callback(finished)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # Просьба остаётся активной для штатного ожидания простоя/обновления, пока копирование не кончится.
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    pass
                except Exception:
                    break
            raise

    async def _op_chat_rename(self, frame, after):
        await self._manage_chat(frame, "rename_chat", sessions.rename, frame["title"])
        return {}

    async def _op_chat_delete(self, frame, after):
        await self._manage_chat(frame, "delete_chat", sessions.delete)
        self._histories.clear()
        return {}

    async def _manage_chat(self, frame, method, claude, *args):
        """Переименовать или удалить сессию штатным способом помощника; идёт ход или ветвление — `running`.
        OpenCode и DeepSeek Harness такого по ACP не дают — честный отказ; удалить «Новый чат» без хода (сессии у
        помощника нет) — `not_found`: студии остаётся убрать свою строку."""
        engine = frame.get("engine", "claude")
        runner = self._runner(frame)
        feature = method.removesuffix("_chat")
        if engine in ("opencode", "deepseek", "antigravity", "pi") and (
                runner is None or feature not in (runner.catalog or {}).get("features", ())):
            backend = self._runner(frame)
            if method == "delete_chat" and backend is not None:
                project = await self._project(frame)
                rows, complete = await backend.chat_listing(project)
                if complete and all(item["chat"] != frame["chat"] for item in rows):
                    raise Refused("not_found", "нет такого чата")
            raise Refused("unsupported", f"{NAMES[engine]} не даёт переименовать или удалить сессию из Студии")
        project = await self._project(frame)
        if (engine, frame["chat"]) in self._forking or runner._turn(frame["project"], frame["chat"]) is not None:
            raise Refused("running", "Дождитесь завершения задания")
        if engine not in ("claude", "studio"):
            await getattr(runner, method)(project, frame["chat"], *args)
        else:
            await asyncio.to_thread(claude, project, frame["chat"], *args)

    async def _op_subagents(self, frame, after):
        if frame.get("engine") == "deepseek":
            raise Refused("unsupported")
        project = await self._project(frame)
        if frame.get("engine") == "codex":
            return await self.codex.subagents(project, frame["chat"])
        if frame.get("engine") == "opencode":
            return await self.opencode.subagents(project, frame['chat'])
        runner = self._runner(frame)
        return await asyncio.to_thread(subagents.list_children, project, frame["chat"], choices=runner.choices,
                                       live=runner.children(frame["project"], frame["chat"]))

    async def _op_subagent_history(self, frame, after):
        if frame.get("engine") == "deepseek":
            raise Refused("unsupported")
        project = await self._project(frame)
        if frame.get("engine") == "codex":
            return await self.codex.subagent_history(project, frame["chat"], frame["request_id"])
        if frame.get("engine") == "opencode":
            return await self.opencode.subagent_history(project, frame['chat'], frame['request_id'])
        return await asyncio.to_thread(subagents.history, project, frame["chat"], frame["request_id"])

    async def _op_chat_search(self, frame, after):
        project = await self._project(frame)
        return await self._chat_search(frame, [(frame["project"], None, project)])

    async def _op_chat_search_all(self, frame, after):
        """Общий поиск Студии, чип «Агенты» (`hello.chat_search_all`, 0.47.0): чаты всех проектов корней одной
        просьбой. Пределы `discovery` — на весь запрос (новейшие `discovery.MAX_CHATS` чатов всех проектов); находка
        несёт `project` и `project_name`. Только владельцу: в `SHARED_OPS` её нет."""
        rows, complete = await asyncio.to_thread(projects.scan_catalog, self.cfg)
        result = await self._chat_search(frame, [(item["pid"], item["name"], path) for item, path in rows])
        result["complete"] &= complete
        return result

    async def _chat_search(self, frame, places):
        """`places` — [(pid, имя или None, папка)]; имя есть — находки помечаются проектом (поиск по всем)."""
        if not frame["query"].strip():
            return {"items": [], "complete": True, "scanned": 0}
        if self._search_lock.locked():
            raise Refused("busy", "Предыдущий поиск ещё выполняется")
        async with self._search_lock:
            try:
                async with asyncio.timeout(discovery.SEARCH_SECONDS + 1):
                    deadline = time.monotonic() + discovery.SEARCH_SECONDS
                    # Много проектов — списки чатов не дольше двух третей срока: остальное — на чтение истории.
                    listing = deadline - (discovery.SEARCH_SECONDS / 3 if len(places) > 1 else 0)
                    catalog, complete, where = [], True, {}
                    for pid, name, project in places:
                        if time.monotonic() >= listing:
                            complete = False
                            break
                        rows = []
                        try:
                            rows += await asyncio.wait_for(asyncio.to_thread(sessions.chats, project, self.runner.live()),
                                                           min(4, max(.1, listing - time.monotonic())))
                            complete &= len(rows) < limits.CHATS_MAX
                            if frame.get("include_studio") is True and (runner := self.backends.get("studio")):
                                with studio_cli.scope(runner, self.studio_api):
                                    more = await asyncio.wait_for(asyncio.to_thread(sessions.chats, project, runner.live()),
                                                                  min(4, max(.1, listing - time.monotonic())))
                                rows.extend({**item, "engine": "studio"} for item in more)
                                complete &= len(more) < limits.CHATS_MAX
                        except Exception:
                            complete = False
                        for engine in NAMES:
                            backend = self.backends[engine]
                            if backend is not None and backend.catalog is not None:
                                try:
                                    more, full = await asyncio.wait_for(backend.chat_listing(project), min(4, max(.1, listing - time.monotonic())))
                                    rows += more
                                    complete &= full
                                except Exception:
                                    complete = False
                        catalog += rows
                        where.update({(row["chat"], row.get("engine", "claude")): (pid, name) for row in rows})

                    async def history(row, before):
                        pid = where[(row["chat"], row.get("engine", "claude"))][0]
                        return await self._op_history({**frame, "project": pid, "chat": row["chat"],
                            "engine": row.get("engine", "claude"), "before": before, "limit": 100}, [])

                    result = await discovery.search(frame["query"], catalog, history,
                                                    timeout=max(.1, deadline - time.monotonic()))
                    result["complete"] = result["complete"] and complete
                    for hit in result["items"]:
                        pid, name = where[(hit["chat"], hit["engine"])]
                        if name is not None:
                            hit.update(project=pid, project_name=name)
                    return result
            except TimeoutError:
                return {"items": [], "complete": False, "scanned": 0}

    async def _op_activity(self, frame, after):
        items = []
        for engine, runner in self.backends.items():
            if runner is not None and (engine != "studio" or frame.get("include_studio") is True):
                items.extend({**item, "engine": engine} for item in runner.activity())
        return {"items": items}

    async def _op_chats(self, frame, after):
        project = await self._project(frame)
        async def read(name, backend):
            async def load():
                async with asyncio.timeout(30):
                    if name == "claude":
                        rows = await asyncio.to_thread(sessions.chats, project, {})
                    elif name == "studio":
                        with studio_cli.scope(backend, self.studio_api):
                            rows = await asyncio.to_thread(sessions.chats, project, {})
                    elif name == "codex":
                        rows = await backend.chats(project, **({"refresh": True} if frame.get("refresh") else {}))
                    else:
                        return await backend.chat_listing(project)
                    return rows, len(rows) < limits.CHATS_MAX
            try:
                # Срок ответа не отменяет общее чтение и не сбрасывает RPC других проектов.
                async with asyncio.timeout(8):
                    rows, complete = await self._metadata.get((frame["project"], "chats", name), load, ttl=20,
                                                              refresh=bool(frame.get("refresh")))
                live = backend.live()
                paused = {item["chat"] for item in backend.activity()
                          if item["project"] == frame["project"] and item.get("queue_paused") is True} if live else set()
                return [{**item, **({"engine": name} if name != "claude" else {}),
                         "running": item["chat"] in live, "asking": bool(live.get(item["chat"])),
                          **({"queue_paused": True} if item["chat"] in paused else {})} for item in rows], complete
            except Exception as e:
                log.warning("%s: сессии: %s", name, type(e).__name__)
                return [], False
        parts = await asyncio.gather(*(read(name, backend) for name, backend in self.backends.items()
                                      if backend is not None and (name != "studio" or frame.get("include_studio") is True)
                                      and (name in ("claude", "studio") or backend.catalog is not None)))
        return {"items": [item for rows, _ in parts for item in rows], "complete": all(ok for _, ok in parts)}

    async def _op_history_image(self, frame, after):
        project = await self._project(frame)
        data = self._runner(frame).live_image(project, frame["chat"], frame["message_id"], frame["index"])
        if data is None:
            if frame.get("engine", "claude") in ("claude", "studio"):
                data = await asyncio.to_thread(sessions.history_image, project, frame["chat"], frame["message_id"], frame["index"])
            else:
                data = await self._runner(frame).history_image(project, frame["chat"], frame["message_id"], frame["index"])
        if frame.get("shared_projects") is None and not self.open.alive(frame["session"], frame.get("idle_sec", limits.OPEN_IDLE_SEC)):
            raise Refused("closed")
        return data

    async def _op_history(self, frame, after):
        project = await self._project(frame)
        if frame.get("engine") == "studio":
            with studio_cli.scope(self._runner(frame), self.studio_api):
                return await asyncio.to_thread(sessions.history, project, frame["chat"], frame.get("before"), frame["limit"])
        if frame.get("engine", "claude") != "claude":
            return await self._runner(frame).history(project, frame["chat"], frame.get("before"), frame["limit"])
        return await asyncio.to_thread(sessions.history, project, frame["chat"], frame.get("before"), frame["limit"],
                                       index=self._histories)

    def _runner(self, frame):
        return self.backends.get(frame.get("engine", "claude"))

    @property
    def backends(self):
        runners = {"claude": self.runner, **{name: getattr(self, name) for name in NAMES}}
        if self.studio is not None and self.studio.state == "ready":
            runners["studio"] = self.studio.runner
        return runners

    async def _op_usage(self, frame, after):
        return await self._usage.read(frame.get("engine", "claude"), self.cfg.projects_root,
                                      self._runner(frame), refresh=frame.get("refresh", False), model=frame.get("model"),
                                      cli_version=self.cc_version)

    async def _op_usage_reset(self, frame, after):
        engine, key = frame["engine"], frame["idempotency_key"]
        try:
            if engine == "claude":
                if self._claude_reset_lock.locked():
                    raise Refused("busy")
                async with self._claude_reset_lock:
                    return await asyncio.to_thread(subscription.claude_reset, key, self.cc_version, now=self._wall)
            return await self.codex.reset_usage(self.cfg.projects_root, key)
        finally:
            # Даже при потере ответа списание могло состояться. Старое чтение не вернётся в кэш.
            self._usage.cached.pop((engine, None), None)
            self._usage.pending.pop((engine, None), None)

    async def _op_state(self, frame, after):
        project = await self._project(frame)
        result = await self._runner(frame).state(project, frame["chat"], frame.get("model"), frame.get("effort"),
                                                frame.get("access"), **await self._agent_options(frame))
        if frame.get('shared_projects') is not None:
            result.get('settings', {}).pop('additional_directories', None)
        return result

    async def _agent_options(self, frame):
        if frame.get('engine') not in ('opencode', 'antigravity'):
            if frame.get('agent_mode') is not None or frame.get('additional_directories') is not None:
                raise Refused('invalid')
            return {}
        mode, directories = frame.get('agent_mode'), frame.get('additional_directories')
        if directories is not None:
            def resolve():
                result = []
                for value in directories:
                    try:
                        path = Path(value).resolve(strict=True)
                    except OSError:
                        raise Refused('invalid', 'Дополнительный каталог недоступен') from None
                    if not path.is_dir():
                        raise Refused('invalid')
                    if str(path) not in result:
                        result.append(str(path))
                return result
            directories = await asyncio.to_thread(resolve)
        return {key: value for key, value in {'agent_mode': mode, 'additional_directories': directories}.items()
                if value is not None}

    async def _op_turn(self, frame, after):
        link = self._link
        images = frame.get("images", [])
        items = frame.get("attachments", [])
        await asyncio.to_thread(attachments.validate, items, images)
        if not frame["text"].strip() and not images and not items:
            raise Refused("invalid", "задание пустое")
        project = await self._project(frame)
        runner = self._runner(frame)
        options = await self._agent_options(frame)
        policy = TurnPolicy(shared=frame.get("shared_projects") is not None)
        previous = await asyncio.to_thread(runner.choices.details, frame["chat"])
        policy.check(frame.get("access") or previous.get("access"),
                     options.get("additional_directories", previous.get("additional_directories")))
        # Until session/list confirms the scope, only the owner can control a resumed OpenCode turn.
        if frame.get("engine") in ("opencode", "antigravity") and not policy.shared:
            policy.owner_only = True
        if self._link != link:
            raise Refused("closed")
        # Между проверками и start нет await: ветвление резервирует исходный чат на всё копирование.
        if (frame.get("engine", "claude"), frame["chat"]) in self._forking:
            raise Refused("running", "Дождитесь завершения ветвления чата")
        total = sum(len(backend.live()) for backend in self.backends.values()
                    if backend is not None)
        if frame["chat"] not in runner.live() and total >= self.cfg.max_turns:
            raise Refused("busy")
        turn = runner.start(project, frame["project"], frame["chat"], frame["text"],
                            frame.get("model"), frame.get("effort"), images=images,
                            **({"attachments": items} if items else {}),
                            access=frame.get("access"), owner=frame.get("window"), policy=policy, **options)
        return {"turn": turn}

    def _controller(self, frame):
        runner = self._runner(frame)
        if frame.get("shared_projects") is not None:
            active = runner._turn(frame["project"], frame["chat"])
            if active is not None and active.policy.owner_only:
                raise Refused("closed")
        return runner

    async def _op_steer(self, frame, after):
        receipt = frame.get("receipt")
        if receipt is None:
            return await self._steer(frame, self._link)
        if not isinstance(receipt, str) or not VERSION.fullmatch(receipt):
            raise Refused("invalid")
        now = self._now()
        saved = self._steer_receipts
        for key, (at, task) in list(saved.items()):
            if task.done() and now - at > STEER_RECEIPT_SEC:
                del saved[key]
        key = (frame.get("engine", "claude"), frame["project"], frame["chat"], receipt)
        if key not in saved:
            if len(saved) >= STEER_RECEIPTS_MAX:
                oldest = next((name for name, (_, task) in saved.items() if task.done()), None)
                if oldest is None:
                    raise Refused("busy")
                del saved[oldest]
            task = asyncio.create_task(self._steer(frame, self._link))
            saved[key] = (now, task)

            def forget_failure(result):
                if (result.cancelled() or result.exception() is not None) and saved.get(key, (None, None))[1] is result:
                    saved.pop(key, None)

            task.add_done_callback(forget_failure)
        return await asyncio.shield(saved[key][1])

    async def _steer(self, frame, link):
        images = frame.get("images", [])
        items = frame.get("attachments", [])
        await asyncio.to_thread(attachments.validate, items, images)
        if not frame["text"].strip() and not images and not items:
            raise Refused("invalid", "уточнение пустое")
        await self._project(frame)
        if self._link != link:
            raise Refused("closed")
        if frame.get("actor") is not None:
            place = self._queue_place(frame)
            if len(self._unsent) >= UNSENT_MAX or sum(key[:3] == place for key in self._unsent) >= 20:
                raise Refused("busy", "Сначала восстановите оставшиеся уточнения из очереди")
        return await self._controller(frame).steer(frame["project"], frame["chat"], frame["text"], images,
                                               **({"attachments": items} if items else {}),
                                               **({"mode": frame["mode"]} if "mode" in frame else {}),
                                               **({"actor": frame["actor"]} if "actor" in frame else {}),
                                               owner=frame.get("window"))

    async def _op_queue_edit(self, frame, after):
        text = frame.get("text")
        if "text" not in frame or text is not None and (not isinstance(text, str) or len(text) > TURN_TEXT_MAX):
            raise Refused("invalid")
        await self._project(frame)
        return await self._controller(frame).edit_queue(frame["project"], frame["chat"], frame["request_id"],
                                                     frame["version"], text, owner=frame.get("window"))

    async def _op_queue_pause(self, frame, after):
        if type(frame.get("paused")) is not bool:
            raise Refused("invalid")
        await self._project(frame)
        return await self._controller(frame).pause_queue(frame["project"], frame["chat"], frame["paused"],
                                                      owner=frame.get("window"))

    async def _op_claim(self, frame, after):
        if frame.get("window") is None or type(frame.get("fork", False)) is not bool:
            raise Refused("invalid")
        project = await self._project(frame)
        runner = self._controller(frame)
        if frame.get("engine") == "codex":
            return await runner.takeover(project, frame["project"], frame["chat"], frame["window"],
                                         fork=frame.get("fork", False))
        return runner.claim(frame["project"], frame["chat"], frame["window"])

    async def _op_watch(self, frame, after):
        """Хода нет (или он другого проекта) — `{"running": false}` без проверки чата (протокол §4); идёт — снимок
        за ответом."""
        running, frames = await self._runner(frame).watch(frame["project"], frame["chat"])
        for event in frames[1:]:
            self._remember_done(event)
        after.extend(frames)
        place = self._queue_place(frame)
        unsent = [{"id": key[-1], **data} for key, data in self._unsent.items() if key[:3] == place]
        return {"running": running, **({"unsent": unsent} if unsent else {})}

    async def _op_unsent_ack(self, frame, after):
        items = frame.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= UNSENT_MAX or any(
                not isinstance(item, str) or not ID.fullmatch(item) for item in items):
            raise Refused("invalid")
        place = self._queue_place(frame)
        for item in items:
            key = (*place, item)
            version = self._unsent.get(key, {}).get("version")
            versions = frame.get("versions", {})
            if version is None or (isinstance(versions, dict) and versions.get(item) == version):
                self._unsent.pop(key, None)
        return {}

    @staticmethod
    def _queue_place(frame):
        return frame["project"], frame["chat"], frame.get("actor")

    async def _op_answer(self, frame, after):
        watched = frame.get("watched")
        if watched is not None and not (isinstance(watched, list) and len(watched) <= limits.WATCHED_MAX
                                        and all(isinstance(w, str) and SESSION.fullmatch(w) for w in watched)):
            raise Refused("invalid")
        runner = self._controller(frame)
        takeover = runner.check_owner(frame["project"], frame["chat"], frame.get("window"), watched) is True
        runner.answer(frame["project"], frame["chat"], frame["request_id"], frame.get("decision"),
                      frame.get("message"), frame.get("answers"))
        if takeover:  # окно-владельца никто не смотрит: управление — ответившему (событие `ownership`)
            runner.claim(frame["project"], frame["chat"], frame["window"])
        return {}

    async def _op_stop(self, frame, after):
        self._controller(frame).check_owner(frame["project"], frame["chat"], frame.get("window"))
        await self._runner(frame).stop(frame["project"], frame["chat"])
        return {}

    async def _op_files(self, frame, after):
        project = await self._project(frame)
        return await asyncio.to_thread(files.list_dir, project, frame["path"])

    async def _op_file_stats(self, frame, after):
        project = await self._project(frame)
        if self._file_stats_lock.locked():
            raise Refused("busy", "подсчёт уже идёт — дождитесь завершения")
        async with self._file_stats_lock:
            return await asyncio.to_thread(file_stats.scan, project, frame["path"])

    async def _op_read(self, frame, after):
        project = await self._project(frame)
        return await asyncio.to_thread(files.read_text, project, frame["path"])

    async def _op_read_part(self, frame, after):
        project = await self._project(frame)
        return await asyncio.to_thread(files.read_part, project, frame["path"], frame["offset"], frame.get("expected"))

    async def _op_visualization(self, frame, after):
        project = await self._project(frame)
        result = await asyncio.to_thread(visualizations.read, project, frame["source"],
                                         codex_home=frame.get("shared_projects") is None)
        if frame.get("shared_projects") is None and not self.open.alive(frame["session"], frame.get("idle_sec", limits.OPEN_IDLE_SEC)):
            raise Refused("closed")
        return result

    async def _op_file_operation(self, frame, after):
        project = await self._project(frame)
        async with self._files_lock:
            return await asyncio.to_thread(files.operate, project, frame["operation"], frame["path"],
                                           frame.get("destination"))

    async def _op_file_upload(self, frame, after):
        project = await self._project(frame)
        async with self._files_lock:
            if "transfer" in frame:
                if frame["replace"] or frame.get("shared_projects") is not None:
                    raise Refused("invalid")
                return await self._upload_part(project, frame)
            return await asyncio.to_thread(files.upload, project, frame["path"], frame["data"], frame["replace"])

    async def _upload_part(self, project, frame):
        token, offset, total = (frame.get(k) for k in ("transfer", "offset", "total"))
        if (not isinstance(token, str) or not SESSION.fullmatch(token) or type(total) is not int
                or type(offset) is not int or not 0 <= offset < total <= 2 << 30):
            raise Refused("invalid")
        key = (frame["session"], project, frame["path"], token)
        entry = self._incoming.pop(key, None)
        if entry:
            incoming, timer = entry
            timer.cancel()
        elif offset:
            raise Refused("invalid")
        elif len(self._incoming) >= 3:
            raise Refused("busy")
        else:
            try:
                incoming = await asyncio.to_thread(files.Incoming, project)
            except OSError:
                raise Refused("busy", files.NO_ACCESS) from None

        def expire():
            self._incoming.pop(key, None)
            incoming.close()

        generation = self._link
        writing = asyncio.create_task(asyncio.to_thread(incoming.write, project, frame["path"], frame["data"], offset, total))
        keep = False
        try:
            done = await asyncio.shield(writing)
            if self._link != generation or not self.open.alive(frame["session"], frame.get("idle_sec", limits.OPEN_IDLE_SEC)):
                raise Refused("closed")
            if done:
                incoming.publish(project, frame["path"])
            else:
                self._incoming[key] = (incoming, asyncio.get_running_loop().call_later(180, expire))
                keep = True
            return {"complete": done}
        except FileExistsError:
            raise Refused("exists", "файл или папка с таким именем уже существует") from None
        except OSError:
            raise Refused("busy", files.NO_ACCESS) from None
        finally:
            if not keep:
                await asyncio.gather(writing, return_exceptions=True)
                await asyncio.to_thread(incoming.close)

    async def _op_file_search(self, frame, after):
        project = await self._project(frame)
        if self._grep_lock.locked():
            raise Refused("busy", "Предыдущий поиск ещё выполняется")
        async with self._grep_lock:
            return await asyncio.to_thread(discovery.grep, project, frame["path"], frame["query"])

    async def _op_raw(self, frame, after):
        project = await self._project(frame)
        return await asyncio.to_thread(files.read_raw, project, frame["path"])

    async def _op_save(self, frame, after):
        project = await self._project(frame)
        async with self._files_lock:
            return await asyncio.to_thread(files.save_text, project, frame["path"], frame["text"], frame["version"])

    async def _op_git(self, frame, after):
        project = await self._project(frame)
        return await asyncio.to_thread(gitinfo.status, project)

    async def _op_git_compare(self, frame, after):
        project = await self._project(frame)
        return await asyncio.to_thread(gitinfo.compare, project, frame["path"])

    async def _op_skills(self, frame, after):
        """Навыки проекта без текста (протокол §26); список кэшируется, как сводка проекта."""
        project = await self._project(frame)
        return await self._metadata.get((frame["project"], "skills"),
                                        lambda: asyncio.to_thread(skills.list_skills, project), ttl=20)

    async def _op_skill(self, frame, after):
        project = await self._project(frame)
        return await asyncio.to_thread(skills.read_skill, project, frame["name"], frame["folder"])


def _error(rid: str) -> dict:
    return {"t": "res", "id": rid, "ok": False, "code": "error", "message": "ошибка моста"}
