"""Просьбы студии (протокол §2.2, §3, §4): проверка полей, открытость сессий (PIN — на машине), исполнение.

Всё блокирующее — в потоке (`asyncio.to_thread`): цикл держит пинги канала."""

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Callable
from pathlib import Path

from . import (cli, computer_info, desktop, discovery, events, files, history_images, host, journal, limits, mcp,
               metadata, mirror, permissions, projects, selfcheck, sessions, skills, store, subscription, visualizations)
from . import studio_cli
from .request_files import FileRequests
from .request_projects import ProjectRequests
from .request_chats import ChatRequests
from .request_fields import (
    ID, ID_MAX, NAMES, SESSION, STEER_RECEIPTS_MAX, STEER_RECEIPT_SEC, TURN_TEXT_MAX, UNSENT_MAX,
    VERSION,
)
from .errors import Refused
from .software import INSTALLATION, PROGRAMS, Software
from .pin import OpenSessions, PinStore
from .turns import REQUEST_ID, Runner

log = logging.getLogger(__name__)

PIN_FIELD_MAX = 64
ASK_KINDS = ("permission", "question")  # виды карточек, досылаемых после обрыва (протокол §18)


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
    "message_delete": ("project", "chat", "message_id"),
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


class Agent(FileRequests, ProjectRequests, ChatRequests):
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
                 "codex_prompt_revert": True,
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
        if self.software.busy and (op in ('turn', 'chat_fork', 'message_delete', 'agent_update', 'mirror_begin') or
                self.software.state == 'updating' and op not in (
                    'computer_info', 'terminal_info', 'self_check', 'agent_log', 'software_versions', 'software_update', 'software_update_cancel',
                    'agent_update_status', 'agent_update_cancel') and not op.startswith('desktop_')):
            raise Refused('busy', 'Обновление программы — дождитесь завершения')
        if self.updater is not None and self.updater.busy and op in (
                "turn", "save", "file_operation", "file_upload", "worktree_create", "project_create", "chat_fork", "desktop_start",
                "mcp_save", "usage_reset", "mirror_begin", "studio_install", "message_delete"):
            raise Refused("busy", "Мост обновляется — дождитесь перезапуска")
        if frame.get("window") is not None and not (
                isinstance(frame["window"], str) and SESSION.fullmatch(frame["window"])):
            raise Refused("invalid")
        if (actor := frame.get("actor")) is not None and (type(actor) is not int or actor <= 0):
            raise Refused("invalid")
        engine = frame.get("engine", "claude")
        if "replace_message_id" in frame:
            if op != "turn" or engine != "codex" or not self._field(op, "message_id", frame["replace_message_id"]):
                raise Refused("invalid")
            if scope is not None:
                raise Refused("closed")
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
                       None if frame.get("additional_directories") is None else tuple(frame["additional_directories"]))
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

def _error(rid: str) -> dict:
    return {"t": "res", "id": rid, "ok": False, "code": "error", "message": "ошибка моста"}
