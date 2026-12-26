"""Эталон для запуска из исходников без Cargo и проверки паритета. В установщики не входит."""
import hashlib
from collections import deque

from . import limits
from .request_fields import ID, SESSION


def derive_pin(value, salt):
    return hashlib.scrypt(value.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)


class Sessions:
    def __init__(self):
        self.seen = {}

    def __len__(self):
        return len(self.seen)

    def open(self, session, now):
        self.seen[session] = now

    def check(self, session, now, idle_sec, touch):
        seen = self.seen.get(session)
        if seen is None or now - seen > idle_sec:
            self.close(session)
            return False
        if touch:
            self.open(session, now)
        return True

    def close(self, session):
        self.seen.pop(session, None)

    def clear(self):
        self.seen.clear()


class Policy:
    def __init__(self, fields, shared, readonly, safe, idle):
        self.fields, self.shared, self.readonly, self.safe, self.idle = fields, shared, readonly, safe, idle

    def classify(self, frame):
        op = frame.get("op")
        name = op if isinstance(op, str) and (op == "open" or op in self.fields) else "?"
        read = name in self.safe
        return name, name in self.fields and not name.startswith("software_"), name != "?" and not read, read

    def admit(self, frame, op, sessions, now, exiting, restarting):
        if not ID.fullmatch(frame["id"]):
            return "invalid"
        session = frame.get("session")
        if not (isinstance(session, str) and SESSION.fullmatch(session)):
            return "invalid"
        idle_sec = frame.get("idle_sec", self.idle)
        if type(idle_sec) is not int or not 60 <= idle_sec <= 604800:
            return "invalid"
        # Фоновая просьба студии (опрос, не действие владельца) проверяет срок PIN, но не продлевает его.
        passive = frame.get("passive", False)
        if type(passive) is not bool:
            return "invalid"
        scope = frame.get("shared_projects")
        if scope is not None:
            if (not isinstance(scope, list) or not 1 <= len(scope) <= 1000
                    or any(not isinstance(p, str) or not ID.fullmatch(p) for p in scope)):
                return "invalid"
            # Разрешение выдаёт аутентифицированный сервер на каждую просьбу. PIN компьютера не открываем.
            if op not in self.shared or (op not in ("projects", "activity") and
                    ("project" not in self.fields[op] or frame.get("project") not in scope)):
                return "closed"
        readonly = frame.get("shared_readonly", False)
        if type(readonly) is not bool:
            return "invalid"
        if readonly and (scope is None or op not in self.readonly):
            return "closed"
        if exiting and op not in self.safe and op not in ("mirror_chunk", "mirror_apply", "mirror_abort"):
            return "exiting"
        if restarting and op not in ("agent_update_status", "agent_update_cancel"):
            return "restarting"
        if op == "open":
            return ""
        if scope is None and not sessions.check(session, now, idle_sec, False):
            return "closed"
        return "" if op in self.fields else "invalid"

    def busy(self, op, software_busy, updating, bridge_busy):
        if software_busy and (op in ('turn', 'chat_fork', 'message_delete', 'agent_update', 'mirror_begin') or
                updating and op not in (
                    'computer_info', 'terminal_info', 'self_check', 'agent_log', 'software_versions', 'software_update', 'software_update_cancel',
                    'agent_update_status', 'agent_update_cancel') and not op.startswith('desktop_')):
            return "software"
        if bridge_busy and op in (
                "turn", "save", "file_operation", "file_upload", "worktree_create", "project_create", "chat_fork", "desktop_start",
                "mcp_save", "usage_reset", "mirror_begin", "studio_install", "message_delete"):
            return "restarting"
        return ""


class Connection:
    def __init__(self):
        self.fails = 0

    def closed(self, code, welcomed):
        if welcomed:
            self.fails = 0
        if code in (4401, 4409):
            return ("revoked" if code == 4401 else "replaced"), None
        if code == 4400:
            return "offline", limits.PROTOCOL_PAUSE_SEC
        pause = limits.BACKOFF[min(self.fails, len(limits.BACKOFF) - 1)]
        self.fails += 1
        return ("disabled" if code == 4403 else "offline"), pause

    def welcome(self, agent, frame):
        agent.new_link(reconnect=True)
        if frame.get("completions") is True:
            return agent.completions(asks=frame.get("pending_asks") is True, open_asks=frame.get("open_asks") is True,
                                     turns=frame.get("completion_turn") is True)

    def receive(self, agent, frame):
        t = frame.get("t")
        if t == "req":
            return True
        if t == "studio_info" and agent.studio is not None:
            agent.studio.checked(frame)
        elif t == "studio_api" and getattr(agent, "studio_api", None) is not None:
            agent.studio_api.receive(frame)
        elif t in ("close", "desktop_close"):
            session = frame.get("session")
            if isinstance(session, str):
                if t == "close":
                    agent.close_session(session)
                else:
                    agent.desktop.revoke(session)
        return False


class Outbox:
    def __init__(self):
        self.control, self.stream, self.pending = deque(), deque(), {}
        self.closing = self.flush = False

    def __len__(self):
        return len(self.control) + len(self.stream) + self.flush

    def push(self, frame, limit):
        if frame is None:
            self.flush = True
            return True
        terminal = frame.get("e", {}).get("k") in ("ask", "asked", "done")
        if self.closing or len(self) >= limit:
            self.closing = True
            if not terminal or len(self) >= limit + 32:
                return False
        turn = frame.get("turn")
        if frame.get("t") == "ev" and (not terminal or turn in self.pending):
            self.pending[turn] = self.pending.get(turn, 0) + 1
            self.stream.append((turn, frame))
        else:
            self.control.append(frame)
        return True

    def pop(self):
        if self.control:
            return self.control.popleft()
        if self.stream:
            turn, frame = self.stream.popleft()
            self.pending[turn] -= 1
            if not self.pending[turn]:
                del self.pending[turn]
            return frame
        self.flush = False


ASK_KINDS = ("permission", "question")


class Replay:
    def __init__(self, limit):
        self.limit = limit
        self._missed: dict[str, dict] = {}  # chat → конец хода, не ушедший в канал (протокол §18); только память
        self._sending: dict[str, dict] = {}  # последний кадр досылки: вернётся в `_missed`, если не уйдёт
        self._asks: dict[str, dict] = {}  # chat → открытая карточка, возникшая без канала (§18, `welcome.pending_asks`)
        self._sending_asks: dict[str, dict] = {}  # карточки последнего кадра досылки

    @property
    def completed(self):
        return len(self._missed)

    @property
    def pending(self):
        return len(self._asks)

    def missed(self, frame, now) -> None:
        """Кадр не ушёл в канал: конец хода запоминается для досылки после `welcome` (`completions`), по одному на
        чат, не больше `self.limit`; так же — открытая карточка (`ask`): последняя на чат, пока её не
        закрыл `asked` или конец хода. Прочие кадры пропадают, как раньше."""
        if isinstance(frame, dict) and frame.get("t") == "completions":
            # Кадр досылки не ушёл: его завершения (с прежним временем) — старше запомненных после него; карточки —
            # если чат с тех пор не дал новой карточки или конца хода.
            done = [i for i in frame["items"] if i["status"] not in ASK_KINDS]
            older = {i["chat"]: self._sending.get(i["chat"], {**i, "at": now - i["ago"]})
                     for i in done if i["chat"] not in self._missed}
            self._missed = {**older, **self._missed}
            # Уже известные студии карточки (`known`) не возвращаются: следующий канал соберёт их у ходов заново.
            asks = {i["chat"]: self._sending_asks.get(i["chat"], {**i, "at": now - i["ago"]})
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
                     **({"project_name": frame["project_name"]} if "project_name" in frame else {}), "at": now}
            if e.get("k") == "ask" and e.get("kind") in ASK_KINDS:
                self._asks.pop(chat, None)
                self._asks[chat] = {**place, "status": e["kind"], "request_id": e.get("request_id")}
                while len(self._asks) > self.limit:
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
        while len(self._missed) > self.limit:
            self._missed.pop(next(iter(self._missed)))

    def take(self, now, asks, open_asks, turns, active):
        """Кадр досылки завершений (и забыть их) или `None`, если досылать нечего. `asks` — студия принимает и
        открытые карточки (`welcome.pending_asks`); иначе они отбрасываются: прежняя студия отбила бы весь кадр.
        `open_asks` (`welcome.open_asks`) — ещё и все прочие открытые карточки ходов с `known: true` (о них студия
        уже слала push, но после перезапуска службы их не помнит), у всех карточек — `request_id`.

        Студия отбрасывает кадр длиннее `self.limit` целиком: карточки (ждут ответа) — первыми, концы
        ходов — на остаток места, самые старые сверх него забываются."""
        pending = self._asks if asks or open_asks else {}
        self._sending_asks, self._asks = pending, {}
        fresh = {(item["chat"], item.get("request_id")) for item in pending.values()}
        known = [item for item in active if (item["chat"], item["request_id"]) not in fresh] if open_asks else []
        if not self._missed and not pending and not known:
            return None
        hidden = ("at",) if open_asks else ("at", "request_id")
        if not turns:
            hidden += ("turn",)
        room = max(0, self.limit - len(pending))
        missed = dict(list(self._missed.items())[len(self._missed) - room:]) if len(self._missed) > room else self._missed
        items = [{**{k: v for k, v in item.items() if k not in hidden and v is not None}, "ago": max(0, int(now - item["at"]))}
                 for item in (*missed.values(), *pending.values())]
        items += [{**item, "known": True, "ago": 0} for item in known][:max(0, self.limit - len(items))]
        self._sending, self._missed = missed, {}
        return {"t": "completions", "items": items}
