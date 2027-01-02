"""Каталог моста: настройки (config.json), ключ устройства (key.bin под DPAPI), выбор чатов (choices.json)."""

import dataclasses
import json
import logging
import os
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from . import dpapi, host, limits
from .atomic import write_atomic
from .native import core

log = logging.getLogger(__name__)

CONFIG = "config.json"
KEY = "key.bin"
CHOICES = "choices.json"
CHOICES_MAX = 500
CODE_SIZES = f"code-sizes-v{limits.CODE_SIZE_VERSION}.json"
_CODE_SIZES_LOCK = threading.Lock()


def read_code_sizes() -> dict[str, int]:
    """Последние успешные замеры по хешу каталога. Ошибка кэша не мешает показать проекты."""
    try:
        with (home() / CODE_SIZES).open("rb") as stream:
            raw = json.load(stream)
        return core.code_sizes(raw)
    except (OSError, ValueError, RecursionError):
        return {}


def remember_code_size(key: str, size: int) -> None:
    with _CODE_SIZES_LOCK:
        sizes = read_code_sizes()
        if not core.remember_size(sizes, key, size):
            return
        try:
            write_atomic(home() / CODE_SIZES, json.dumps(sizes).encode("ascii"))
        except OSError:
            pass


@dataclasses.dataclass
class Config:
    url: str = "https://studio.example.com"
    agent_id: int | None = None
    name: str = ""
    projects_root: str = ""
    projects_roots: list[str] = dataclasses.field(default_factory=list)
    projects_legacy_root: str = ""
    project_namespaces: dict[str, str] = dataclasses.field(default_factory=dict)
    autostart: bool = True
    login: str = ""  # логин учётки студии: из ответа привязки и `welcome`; только для окна и трея
    theme: str = "auto"  # прежние настройки следуют Windows, явный выбор окна — light или dark
    max_turns: int = limits.MAX_TURNS  # общий предел одновременных заданий всех помощников
    max_turns_revision: int = 1  # переход установленных мостов на новый общий предел
    desktop_enabled: bool = False  # меняется только в локальном окне; сохраняется между запусками

    def __post_init__(self) -> None:
        if not self.projects_roots and self.projects_root:
            self.projects_roots = [self.projects_root]
        if self.projects_roots:
            self.projects_root = self.projects_roots[0]
        if not self.projects_legacy_root:
            self.projects_legacy_root = self.projects_root

    def set_project_roots(self, roots: list[str]) -> None:
        """Порядок папок — порядок добавления; один настоящий путь указывается только один раз.

        Хранится настоящий путь (`realpath`): junction, symlink, `subst` и подключённый сетевой диск (`\\\\сервер\\…`)
        не расходятся между проверками и не зависят от буквы диска в сеансе моста. id проектов не меняются:
        они считаются от настоящего пути и прежде."""
        unique = core.project_roots(roots)
        if not self.projects_legacy_root and unique:
            self.projects_legacy_root = unique[0]
        self.projects_roots = unique
        self.projects_root = unique[0] if unique else ""


def home() -> Path:
    """STUDIO_AGENT_HOME, иначе %LOCALAPPDATA%\\studio-agent; каталог создаётся."""
    h = Path(os.environ.get("STUDIO_AGENT_HOME") or host.data_home())
    host.private_dir(h, parents=True, exist_ok=True)
    return h


def repair_acl(h: Path) -> int:
    """Запуск ядра на Windows: каталог моста и вложенные каталоги с DACL режима 0o700 прежних версий снова наследуют
    ACL профиля (`winacl.repair_tree`). Удаётся сеансу с правом WRITE_DAC — владельцу каталога или сеансу с
    повышением; папку, созданную с повышением, обычный сеанс не читает и не исправит. Итог — число исправленных."""
    if host.MACOS or host.LINUX:
        return 0
    from . import winacl
    return winacl.repair_tree(h)


def load_config(h: Path) -> Config:
    """Настройки; нет файла — по умолчанию. Битый файл (не JSON, не объект, поле не того вида) — тоже по умолчанию
    («не настроен», окно настройки) со строкой в журнале; файл не перезаписывается, пока владелец не сохранит."""
    try:
        raw = json.loads((h / CONFIG).read_text("utf-8"))
        values = core.bridge_config(raw)
    except FileNotFoundError:
        return Config()
    except (OSError, ValueError) as e:  # и без прав на чтение: окно настройки, а не молчаливый незапуск
        log.warning("config.json не читается: %s", type(e).__name__)
        return Config()
    return Config(**values)


def migrate_config(h: Path) -> Config:
    """При запуске один раз перевести прежние настройки на 12, сохранив последующие ручные изменения."""
    cfg = load_config(h)
    if cfg.max_turns_revision < 1:
        cfg.max_turns = limits.MAX_TURNS
        cfg.max_turns_revision = 1
        save_config(h, cfg)
    return cfg


def save_config(h: Path, cfg: Config) -> None:
    text = json.dumps(dataclasses.asdict(cfg), ensure_ascii=False, indent=2)
    write_atomic(h / CONFIG, text.encode("utf-8"))


def save_key(h: Path, key: str) -> None:
    write_atomic(h / KEY, dpapi.protect(key.encode("utf-8")))


_CHOICE_PROJECT = ContextVar("choice_project", default=(None, False))


@contextmanager
def choice_project(project, shared):
    token = _CHOICE_PROJECT.set((project, shared))
    try:
        yield
    finally:
        _CHOICE_PROJECT.reset(token)


class Choices:
    """Выбор модели и усилия по чатам (`choices.json`): не больше `CHOICES_MAX` чатов, старые прочь.

    Блокирующее — звать через `asyncio.to_thread`; замок — два хода пишут файл из разных потоков."""

    def __init__(self, h: Path):
        self.path = h / CHOICES
        self._lock = threading.Lock()

    def _load(self, *, writing=False) -> dict:
        try:
            raw = json.loads(self.path.read_text("utf-8"))
            if not isinstance(raw, dict):
                raise ValueError
            return raw
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, RecursionError) as error:
            if writing:
                raise OSError("choices unavailable") from error
            return {}

    def get(self, chat: str) -> tuple[str | None, str | None]:
        item = self.details(chat)
        model, effort = item.get("model"), item.get("effort")
        return (model if isinstance(model, str) else None), (effort if isinstance(effort, str) else None)

    def details(self, chat: str) -> dict:
        with self._lock:
            return core.scoped_choice(self._load(), chat, *_CHOICE_PROJECT.get())

    def needs_binding(self, chat: str) -> bool:
        with self._lock:
            item = self._load().get(chat)
            return isinstance(item, dict) and item.get("project") is None

    def bind_legacy(self, chat: str, project: str) -> None:
        """После сверки сессии обновить только старую запись, не затирая параллельный выбор."""
        with self._lock:
            data = self._load(writing=True)
            item = data.get(chat)
            if isinstance(item, dict) and item.get("project") is None:
                item["project"] = project
                write_atomic(self.path, json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def _update(self, data: dict, chat: str, values: dict) -> None:
        """Обновление уже прочитанного файла под замком."""
        core.update_choice(data, chat, values, CHOICES_MAX, *_CHOICE_PROJECT.get())
        write_atomic(self.path, json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def update(self, chat: str, **values) -> None:
        with self._lock:
            self._update(self._load(writing=True), chat, values)

    def put(self, chat: str, model: str | None, effort: str | None) -> None:
        self.update(chat, model=model, effort=effort)

    def add_turn(self, chat: str, turn_ms: int) -> int:
        """Время хода: `turn_ms` — последний ход, `session_ms` — сумма ходов чата через Studio; возвращает сумму."""
        with self._lock:
            data = self._load(writing=True)
            session_ms = core.session_time(data, chat, turn_ms)
            self._update(data, chat, {"turn_ms": turn_ms, "session_ms": session_ms})
        return session_ms


def load_key(h: Path) -> str | None:
    """Ключ устройства; нет файла или блоб не читается (чужая учётка, порча) — None."""
    try:
        return dpapi.unprotect((h / KEY).read_bytes()).decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
