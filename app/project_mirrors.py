"""Зеркала проекта — группа равноправных копий на мостах владельца (`mirror_groups`). Маршруты — от открытого
проекта (текущая копия): список остальных копий, сверка и отправка в выбранную; `all_router` — все зеркала учётки
(«Настройки» → «Агенты»): список, «синхронизировать после хода» и «Отвязать», в том числе копию исчезнувшего проекта.
После успешного хода в проекте копии с этим флажком сервер сам сравнивает её с остальными копиями (`after_turn`).
Содержимое файлов проходит только по каналу."""

import asyncio
import hashlib
import json
import logging
import ntpath
import posixpath
import re
import secrets
import sqlite3
from contextlib import contextmanager
from typing import Annotated, NamedTuple

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, StrictBool, ValidationError

import auth
import bridge
import claude_code as code
import clock
import mirror_groups
import project_access
import push
import state

router = APIRouter(prefix="/api/code/agents/{aid}/projects/{pid}/mirrors", default_response_class=code._BridgeJSON)
all_router = APIRouter(prefix="/api/code/mirrors", default_response_class=code._BridgeJSON)
log = logging.getLogger("studio")
CHUNK = 4 * 1024 * 1024
MAX_ENTRIES = 150_000
DISCOVERY_CAP = "project_mirror_discovery"
EXCLUDE_CAP = "mirror_exclude"
PATTERNS_CAP = "mirror_exclude_patterns"
REVISIONS_CAP = "mirror_file_revisions"
GROUPS_CAP = "mirror_groups"
EXCLUDE_MAX = mirror_groups.EXCLUDE_MAX
SKIP = ["skip", "", 0, 0]
SKIP_REASONS = ("sqlite", "sqlite-journal")  # причина пропуска из моста (`hello.mirror_groups`)
DIR = ["dir", "", 0, 0]
SHA256 = re.compile(r"[0-9a-f]{64}")
REVISION = re.compile(r"[0-9a-f]{32}")
# Как `files.DEVICE` и `files.BAD_CHARS` моста (без `\`: его протокол не пропускает ни на одной ОС).
WINDOWS_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³]) *(?:\..*)?", re.IGNORECASE)
WINDOWS_BAD = set(':*?"<>|')
EXTERNAL_GIT = "Папка использует внешний каталог Git. Выберите основной репозиторий или отдельный клон."
TRANSFERS = {}  # id компьютера назначения → задача передачи
RESULTS = {}  # (id текущей копии, id другой копии) → ход передачи
REENTER = "настройка зеркала недоступна после смены ключа — отвяжите зеркало и привяжите заново"
CHANGED = "настройки зеркала изменились — повторите"
BAD_PROJECT = "мост вернул неверные сведения о проекте"
BAD_DESTINATION = "мост вернул неверное назначение зеркала"
NOT_FOUND = "зеркало проекта не найдено"
BUSY = "дождитесь окончания передачи зеркала"
#: отказ моста без `hello.mirror_groups` (до 0.45.0) при открытой базе SQLite в проекте
OLD_SQLITE = "обнаружена открытая база SQLite — закройте её и повторите операцию"


class Destination(BaseModel):
    destination: int = Field(gt=0)
    root: str = Field(pattern=r"^[0-9a-f]{16}$")
    name: str = Field(min_length=1, max_length=120)
    existing: bool = False
    #: папка уже в другой группе копий — текущая копия присоединяется к ней (или группы сливаются)
    join: bool = False
    #: в группе папки уже есть прежняя копия этого компьютера (проект переименован) — снять её
    replace: bool = False


class Sync(BaseModel):
    plan: str = Field(pattern=r"^[0-9a-f]{64}$")
    overwrite: bool = False
    keep: list[Annotated[int, Field(strict=True, ge=0)]] = Field(default_factory=list, max_length=MAX_ENTRIES)


class Exclusions(BaseModel):
    exclude: list[str] = Field(max_length=EXCLUDE_MAX)
    patterns: list[str] | None = Field(None, max_length=EXCLUDE_MAX)


class FileDiff(BaseModel):
    path: str = Field(min_length=1, max_length=code.PATH_MAX)


class Auto(BaseModel):
    auto: StrictBool
    review: StrictBool | None = None


class CopyFolder(BaseModel):
    project: str = Field(pattern=r"^[0-9a-f]{16}$")


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def _digest(value):
    return hashlib.sha256(_json(value).encode("ascii")).hexdigest()


async def _body(request, model, limit=4096):
    raw = await auth.small_body(request, limit)
    if raw is None:
        raise code._refuse(413, "too_large", "настройки зеркала превышают предел")
    try:
        return model.model_validate_json(raw)
    except ValidationError:
        raise code._refuse(422, "invalid", "неверные настройки зеркала") from None


def _owner(request, aid, pid, background=False):
    project_access.owner(request, aid)
    code.check_pid(pid)
    if not code._session_open(request.state.digest, background):
        raise code._refuse(409, "closed", "Сеанс Студии закрыт")


def _copy(cid):
    """Копия с именем её компьютера."""
    return state.DB.execute(f"SELECT {mirror_groups.COPY_COLUMNS}, a.name AS computer FROM mirror_copies c"
                            " JOIN agents a ON a.id=c.agent"
                            " WHERE c.id=?", (cid,)).fetchone()


def _at(agent, root, name, project=None):
    """Копия папки `root`/`name` (или проекта `project`) компьютера `agent`."""
    return state.DB.execute(
        f"SELECT {mirror_groups.COPY_COLUMNS} FROM mirror_copies c"
        " WHERE agent=? AND (root=? AND name_key=? OR project=?) ORDER BY id LIMIT 1",
        (agent, root, mirror_groups.name_key(name), project)).fetchone()


def _address_key(row):
    return tuple(row[key] for key in ("grp", "project", "root", "name_key", "location")) if row is not None else None


def _check_address(row):
    if _address_key(mirror_groups.get(row["id"])) != _address_key(row):
        raise code._refuse(409, "conflict", CHANGED)


def _copy_busy(row):
    return row["agent"] in TRANSFERS or any(row["id"] in key and job["state"] == "running"
                                            for key, job in RESULTS.items())


@contextmanager
def _transaction():
    try:
        with mirror_groups.transaction():
            yield
    except mirror_groups.TooManyExclusions:
        raise code._refuse(409, "patterns", "после объединения больше 64 исключений или шаблонов") from None


def _named(row):
    """`{"name": имя папки копии}` для отказа — какому проекту она назначена (только имя, без пути машины; в журнал
    не идёт). Адрес неизвестен или не расшифровать — пусто."""
    try:
        location = mirror_groups.location(row)
    except InvalidToken:
        return {}
    return {"name": location["name"]} if location is not None and isinstance(location.get("name"), str) else {}


def _computers(rows, without):
    """Имена компьютеров копий без компьютера `without`, по порядку копий, без повторов."""
    return list(dict.fromkeys(row["computer"] for row in rows if row["agent"] != without))


def _item(mine, row):
    """Другая копия группы с точки зрения текущей `mine`. Адрес не расшифровать (сменился `STUDIO_DATA_KEY`) — без
    имени и папки, с `reenter`: список грузится, и копию можно отвязать; адрес ещё неизвестен (копия-источник
    прежнего зеркала) — `unknown`."""
    aid = row["agent"]
    item = {"id": row["id"], "destination": aid, "computer": row["computer"], "online": aid in bridge.LINKS,
            "name": None, "folder": None, "synced": mirror_groups.synced(mine["id"], row["id"]),
            "job": RESULTS.get((mine["id"], row["id"]))}
    try:
        location = mirror_groups.location(row)
    except InvalidToken:
        return {**item, "reenter": True}
    return {**item, **location} if location is not None else {**item, "unknown": True}


def _listing(aid, pid):
    """Список без обращений к мостам (его берёт и цифра на кнопке). `pending` — у компьютера есть копии без `pid`
    или адреса, а текущая не найдена или без адреса: `locate` может их дописать."""
    mine = mirror_groups.find(aid, pid)
    if mine is None:
        return {"copy": None, "items": [], "exclude": [], "pending": bool(mirror_groups.unlocated(aid))}
    result = {"copy": mine["id"], "pending": mine["root"] is None, "auto": bool(mine["auto"]),
              "items": [_item(mine, row) for row in mirror_groups.members(mine["grp"]) if row["id"] != mine["id"]]}
    if mine["review_after_turn"]:
        result["review"] = True
    try:
        result["exclude"], patterns = mirror_groups.exclusion_policy(mine["grp"])
        if patterns:
            result["patterns"] = patterns
    except InvalidToken:
        result.update(exclude=[], exclude_reenter=True)
    return result


def _gone():
    """Копии (или группы) с этим id больше нет — отвязана или слита с другой строкой той же папки. Окно узнаёт
    отказ по признаку `gone`, а не по словам (их переводит страница), и перечитывает список."""
    return code._refuse(404, "not_found", NOT_FOUND, gone=True)


def _pair(request, aid, pid, cid):
    """(текущая копия, другая копия `cid` той же группы); иначе 404."""
    _owner(request, aid, pid)
    mine, other = mirror_groups.find(aid, pid), _copy(cid)
    if mine is None or other is None or other["grp"] != mine["grp"] or other["id"] == mine["id"]:
        raise _gone()
    project_access.owner(request, other["agent"])
    return mine, other


def _where(row):
    """`{name, folder}` копии для просьб мосту; сменился ключ — 409 `reenter`."""
    try:
        return mirror_groups.location(row)
    except InvalidToken:
        raise code._refuse(409, "reenter", REENTER) from None


def _exclude(grp, agents):
    """Постоянные исключения группы: оба моста пары обязаны их понимать — иначе прежний мост назначения увидел бы
    исключённое как лишнее и удалил бы его в копии. Группы уже нет (последнюю другую копию отвязали, компьютер
    отозван, пока передача ждала очереди) — 404 `gone`."""
    try:
        exclude, patterns = mirror_groups.exclusion_policy(grp)
    except InvalidToken:
        raise code._refuse(409, "reenter", REENTER) from None
    except LookupError:
        raise _gone() from None
    if len(patterns) > EXCLUDE_MAX:
        raise code._refuse(409, "patterns", "после объединения слишком много шаблонов исключений")
    if exclude:
        for aid in agents:
            code.require_capability(aid, EXCLUDE_CAP)
    if patterns:
        for aid in agents:
            code.require_capability(aid, PATTERNS_CAP)
    return ({"exclude": exclude} if exclude else {}) | ({"patterns": patterns} if patterns else {})


def _groups(aid):
    link = bridge.LINKS.get(aid)
    return bool(link and link.hello.get(GROUPS_CAP) is True)


def _reasons(aid):
    """Причины пропуска просим только у мостов с `hello.mirror_groups`: прежний мост поля не знает."""
    return {"reasons": True} if _groups(aid) else {}


def _forget():
    """Итоги передач копий, которых больше нет (отвязаны, слиты, сняты заменой)."""
    for key in list(RESULTS):
        if any(mirror_groups.get(cid) is None for cid in key):
            del RESULTS[key]


def _identity(data):
    """`root`, `name`, `folder` копии из `mirror_identity`; проект не прямо в папке проектов — None."""
    root, name, folder = (data.get(key) for key in ("root", "name", "folder"))
    if not isinstance(name, str) or not 1 <= len(name) <= 120:
        raise code._refuse(502, "bridge", BAD_PROJECT)
    if root is None:
        return None
    if (not isinstance(root, str) or not code.PID_RE.fullmatch(root)
            or not isinstance(folder, str) or not 1 <= len(folder) <= 4096):
        raise code._refuse(502, "bridge", BAD_PROJECT)
    return {"root": root, "name": name, "folder": folder}


def _pid(target):
    project = target.get("pid")
    if not isinstance(project, str) or not code.PID_RE.fullmatch(project):
        raise code._refuse(502, "bridge", BAD_DESTINATION)
    return project


async def _ask(request, aid, op, *, timeout=180, background=False, **args):
    # В обоих направлениях доступ должен оставаться доступом владельца, включая каждый блок данных.
    # `background` — передача (`_sync`): её разрешение проверено при запуске незапертой сессией, блокировка экрана
    # по таймеру её не обрывает; выход, гашение сессии, отключение учётки и отзыв компьютера — обрывают.
    project_access.owner(request, aid)
    if not code._session_open(request.state.digest, background):
        raise code._refuse(409, "closed", "Сеанс Студии закрыт")
    code.require_capability(aid, "project_mirror")
    return await code.ask(request, aid, op, quiet=True, reply_timeout=timeout, while_locked=background, **args)


async def _listed(request, aid, op, **args):
    """Список файлов копии (`mirror_scan`, `mirror_destination`). Мост без `hello.mirror_groups` при открытой базе
    SQLite отказывает во всём списке (`OLD_SQLITE`) — окно просит обновить мост этого компьютера: новый мост такую
    базу пропускает."""
    try:
        return await _ask(request, aid, op, **args)
    except HTTPException as error:
        if error.detail.get("code") != "busy" or error.detail.get("message") != OLD_SQLITE or _groups(aid):
            raise
        name = state.DB.execute("SELECT name FROM agents WHERE id=?", (aid,)).fetchone()[0]
        raise code._refuse(409, "unsupported",
                           f"Обновите мост на компьютере «{name}», чтобы он пропускал открытые базы SQLite") from None


def _entries(data, *, missing=False, reasons=None, revisions=None):
    """Список файлов моста. Любой пропуск (`kind == "skip"`, причина — короткая строка) становится обычным `SKIP`:
    будущий мост с новой причиной не ломает сравнение; известная причина из `SKIP_REASONS` — в `reasons[путь]`."""
    entries = data.get("entries")
    if entries is None and missing and "entries" in data:
        return None
    if not isinstance(entries, dict) or len(entries) > MAX_ENTRIES:
        raise code._refuse(502, "bridge", "мост вернул неверный список файлов")
    entries = dict(entries)
    for path, info in list(entries.items()):
        if revisions is not None and isinstance(info, list) and len(info) == 5 and info[0] == "file":
            stamp = info[4]
            if stamp is not None:
                if not isinstance(stamp, str) or not REVISION.fullmatch(stamp):
                    raise code._refuse(502, "bridge", "мост вернул неверный список файлов")
                revisions[path] = stamp
            entries[path] = info = info[:4]
        if not path or path.startswith("/") or len(path) > code.PATH_MAX or not isinstance(info, list) or len(info) != 4:
            raise code._refuse(502, "bridge", "мост вернул неверный список файлов")
        kind, value, size, mode = info
        if kind == "skip" and isinstance(value, str) and len(value) <= 32 and size == 0 and mode == 0:
            if reasons is not None and value in SKIP_REASONS:
                reasons[path] = value
            entries[path] = info = SKIP
        valid = (info in (DIR, SKIP) or
                 kind == "file" and isinstance(value, str) and SHA256.fullmatch(value) and
                 type(size) is int and 0 <= size < 2**63 and type(mode) is int and mode in (0, 1) or
                 kind == "link" and isinstance(value, str) and 0 < len(value) <= code.PATH_MAX and
                 size == 0 and type(mode) is int and mode in (0, 1))
        if not valid:
            raise code._refuse(502, "bridge", "мост вернул неверный список файлов")
    if ".git" in entries and entries[".git"] != DIR:
        raise code._refuse(409, "conflict", EXTERNAL_GIT)
    return entries


def _source_entry(new, old):
    if new is not None and new[0] == "file" and new[3] is None:
        # Windows не сообщает признак исполнения: сохраняем режим существующего файла POSIX.
        return [*new[:3], old[3] if old is not None and old[0] == "file" else 0]
    return new


def _held(old, new, versions):
    """Правило 3: запись копии `old` источник уже держал (`versions` — его записи по этому пути). Режим файла — часть
    записи: тот же файл с другим режимом проходит, только если новая запись сохраняет режим копии (источник Windows
    режима не знает и сохраняет его), — иначе замена молча сняла бы бит исполнения, поставленный в копии."""
    if old is None or old[0] == "skip":
        return False
    if tuple(old) in versions:
        return True
    return (old[0] == "file" and new is not None and new[0] == "file" and new[3] == old[3]
            and any(entry[:3] == tuple(old[:3]) for entry in versions))


def _unsafe_links(tree):
    for name, entry in tree.items():
        if entry[0] != "link":
            continue
        if entry[1].startswith("/"):
            yield name
            continue
        base = name.split("/")[:-1]
        parts = entry[1].split("/")
        hops = 0
        while parts:
            part = parts.pop(0)
            if part in ("", "."):
                continue
            if part == "..":
                if not base:
                    yield name
                    break
                base.pop()
                continue
            candidate = tree.get("/".join([*base, part]))
            if candidate and candidate[0] == "link":
                hops += 1
                if hops > 40 or candidate[1].startswith("/"):
                    yield name
                    break
                parts[:0] = candidate[1].split("/")
            else:
                base.append(part)


def _plan(source, destination, baseline, *, windows=False, held=None, revised=()):
    """`held` — `{путь: {(вид, значение, размер, режим)}}`: что источник уже держал на момент своих синхронизаций
    (`mirror_groups.held`). Запись копии из этого набора — не локальное изменение (правило 3, `_held`)."""
    held = held or {}
    target = destination or {}
    previous = baseline or {}
    updates = {}
    remove = []
    changes = []
    conflicts = 0
    skipped = 0
    # Папка со специальным объектом не может быть удалена или заменена целиком.
    protected = set()
    ignored = {path for tree in (source, target) for path, entry in tree.items() if entry == SKIP}
    merged = {**source, **{path: target[path] for path in ignored if path in target}}
    ignored.update(_unsafe_links(merged))
    for path, entry in target.items():
        if path in ignored:
            while "/" in path:
                path = path.rsplit("/", 1)[0]
                protected.add(path)
    for path in sorted(source.keys() | target.keys()):
        old = target.get(path)
        new = _source_entry(source.get(path), old)
        parent = path
        while parent not in ignored and "/" in parent:
            parent = parent.rsplit("/", 1)[0]
        if parent in ignored or path in protected and new != DIR:
            skipped += 1
            changes.append([path, "skipped", False])
            continue
        if old == new:
            continue
        if new is not None:
            updates[path] = new
        deletion = old is not None and (new is None or old[0] != new[0])
        if deletion:
            remove.append(path)
        conflict = path in revised or old != previous.get(path) and not _held(old, new, held.get(path, ()))
        conflicts += int(conflict)
        text = all(entry is None or entry[0] == "file" and entry[2] <= 128 * 1024 for entry in (old, new))
        keepable = old is not None and old[0] == "file"
        change = [path, "removed" if new is None else "added" if old is None else "changed", conflict,
                  text, keepable, deletion]
        if windows and (key := path.casefold()) != path:
            change.append(key)
        changes.append(change)
    return updates, remove, changes, conflicts, skipped


def _windows_name(path):
    """Путь, который Windows может создать: без `: * ? " < > |`, имён устройств и точки или пробела в конце части."""
    return not WINDOWS_BAD.intersection(path) and not any(
        part[-1:] in (".", " ") or WINDOWS_DEVICE.fullmatch(part) for part in path.split("/"))


def _portable(entries, platform, source_platform):
    if platform == "win32":
        # Windows без режима разработчика не создаёт символических ссылок (`node_modules/.bin`, `.venv/bin`), а
        # имён вроде `aux.c` или `a:b` не создаёт вовсе: такие пути — «пропущен», а не откат всей синхронизации.
        for path, item in entries.items():
            if item[0] == "link" or not _windows_name(path):
                entries[path] = SKIP
        folded = set()
        for path, item in entries.items():
            if item == SKIP:
                continue
            key = path.casefold()
            if key in folded:
                raise code._refuse(409, "conflict", "в проекте есть пути, различающиеся только регистром")
            folded.add(key)
    if platform == "win32" or source_platform == "win32":
        for path, item in entries.items():
            if item[0] == "file":
                entries[path] = [*item[:3], 0 if platform == "win32" else None]
    return entries


def _ancestors(path):
    while "/" in path:
        path = path.rsplit("/", 1)[0]
        yield path


def _selection(plan, selected, updates, remove):
    changes = plan["changes"]
    keys = {change[0]: change[6] for change in changes if len(change) > 6}

    def key(path):
        return keys.get(path, path)

    keep = set()
    for index in selected.keep:
        if index >= len(changes) or len(changes[index]) < 5 or not changes[index][4]:
            raise code._refuse(422, "invalid", "выбранный файл нельзя оставить в копии")
        keep.add(key(changes[index][0]))
    protected = {parent for path in keep for parent in _ancestors(path)}

    def apply(path):
        path = key(path)
        return path not in keep and path not in protected and all(parent not in keep for parent in _ancestors(path))

    if any(conflict and apply(path) for path, _, conflict, *_ in changes) and not selected.overwrite:
        # `local` — признак для окна («Отправить во все копии» помечает такую копию), слова переводит страница.
        raise code._refuse(409, "conflict", "в зеркале есть локальные изменения", local=True)
    if keep:
        updates = {path: entry for path, entry in updates.items() if apply(path)}
        remove = [path for path in remove if apply(path)]
        if not updates and not remove:
            raise code._refuse(422, "invalid", "в плане не осталось изменений")
    return updates, remove


def _source_state(raw, previous, pending):
    """Состояние источника пары: его манифест до приведения к платформе, а для путей, не применённых в копии
    (`pending`), — прежняя запись пары, если она есть."""
    result = {path: entry for path, entry in raw.items() if path not in pending}
    result.update((path, previous[path]) for path in pending if previous and path in previous)
    return result


def _next_baseline(source, current, previous, updates, remove):
    current = current or {}
    confirmed = {path: entry for path, entry in (previous or {}).items() if path in source or path in current}
    confirmed.update((path, entry) for path, entry in current.items()
                     if entry != SKIP and _source_entry(source.get(path), entry) == entry)
    for path in remove:
        confirmed.pop(path, None)
    confirmed.update(updates)
    return confirmed


def _private_destination(aid, project):
    if state.DB.execute("SELECT 1 FROM project_members WHERE agent_id=? AND project=? LIMIT 1",
                        (aid, project)).fetchone() is not None:
        raise code._refuse(409, "conflict", "папка назначения открыта другим пользователям Студии")


def _can_discover(aid):
    link = bridge.LINKS.get(aid)
    return bool(link and link.hello.get("project_mirror") and link.hello.get(DISCOVERY_CAP))


def _candidates(data, aid, folders, projects, names, shared, own):
    """Найденные папки компьютера `aid`. `folders` — `(компьютер, root, name_key) → группа`, `projects` —
    `(компьютер, pid) → группа`, `names` — группа → её копии с именами компьютеров; `own` — группа текущей копии."""
    raw = data.get("items")
    if not isinstance(raw, list):
        return []
    items = []
    for item in raw[:100]:
        if not isinstance(item, dict):
            continue
        project, root, name, folder, match = (item.get(key) for key in ("pid", "root", "name", "folder", "match"))
        if (not all(isinstance(value, str) and code.PID_RE.fullmatch(value) for value in (project, root))
                or not isinstance(name, str) or not 1 <= len(name) <= 120
                or not isinstance(folder, str) or not 1 <= len(folder) <= 4096
                or match not in ("repository", "name")):
            continue
        grp = folders.get((aid, root, mirror_groups.name_key(name))) or projects.get((aid, project))
        if grp is not None and grp == own or (aid, project) in shared:
            continue
        # Копия другой группы — с её компьютерами: привязка присоединит к ней (или сольёт группы).
        items.append({"root": root, "name": name, "folder": folder, "match": match,
                      **({"grouped": _computers(names[grp], aid)} if grp is not None else {})})
    return items


async def _fill(request, row, **ask):
    """Дописать неизвестное о копии по ответу её моста: копии-источнику прежнего зеркала — адрес
    (`mirror_identity`), копии-назначению — `pid` (`mirror_destination`). id оставшейся строки или None."""
    aid = row["agent"]
    if row["root"] is None:
        found = _identity(await _ask(request, aid, "mirror_identity", project=row["project"], **ask))
        if found is None:
            raise code._refuse(502, "bridge", BAD_PROJECT)
        update = found
    else:
        flags = {"metadata_only": True} if _can_discover(aid) else {}
        target = await _ask(request, aid, "mirror_destination", root=row["root"], name=_where(row)["name"],
                            **flags, **ask)
        update = {"project": _pid(target)}
    with _transaction():
        if mirror_groups.get(row["id"]) is None:
            return None
        _check_address(row)
        return mirror_groups.place(row["id"], **update)


async def _locate(request, aid):
    """Копии компьютера без `pid` или адреса (перенос прежних зеркал) — по ответам его моста. Отказ по одной копии
    не прерывает остальные; адрес копии-источника умеет назвать только мост с `mirror_groups`."""
    groups = _groups(aid)
    metadata = _can_discover(aid)
    for row in mirror_groups.unlocated(aid):
        if row["root"] is None and not groups or row["root"] is not None and not metadata:
            continue
        try:
            await _fill(request, row, passive=True, timeout=25)
        except HTTPException as error:
            log.info("зеркало: копия %d без адреса: %s", row["id"], error.detail.get("code"))


async def _address(request, other, background=False):
    """(копия, её `{name, folder}`) для записи; у копии-источника прежнего зеркала адреса ещё нет — спросить её мост."""
    if other["root"] is None:
        if other["agent"] not in bridge.LINKS:
            raise code._refuse(409, "offline", "компьютер не на связи")
        if not _groups(other["agent"]):
            raise code._refuse(409, "unsupported", "Обновите мост на компьютере копии")
        cid = await _fill(request, other, background=background, timeout=25)
        other = _copy(cid) if cid is not None else None
        if other is None:
            raise _gone()
    return other, _where(other)


@router.post("/discover")
async def discover(aid: int, pid: str, request: Request, destination: int | None = None):
    _owner(request, aid, pid)
    if destination is not None:
        project_access.owner(request, destination)
    if aid not in bridge.LINKS:
        raise code._refuse(409, "offline", "компьютер не на связи")
    if not _can_discover(aid):
        return {"available": False, "devices": []}
    uid = request.state.user.id
    mine = mirror_groups.find(aid, pid)
    own = mine["grp"] if mine is not None else None
    copies = state.DB.execute(
        "SELECT c.grp, c.agent, c.project, c.root, c.name_key, a.name AS computer FROM mirror_copies c"
        " JOIN agents a ON a.id=c.agent WHERE a.user_id=? ORDER BY c.id", (uid,)).fetchall()
    # Компьютеры, где копия группы уже есть, не опрашиваются: вторую копию туда не добавить.
    grouped = {row["agent"] for row in copies if row["grp"] == own}
    agents = [agent for agent in state.DB.execute(
        "SELECT id, name, user_id, has_pin FROM agents WHERE user_id=? AND id<>? AND (? IS NULL OR id=?) ORDER BY id",
        (uid, aid, destination, destination)) if agent["id"] not in grouped]
    if not agents:
        return {"available": True, "devices": []}
    source = await _ask(request, aid, "mirror_identity", project=pid, passive=True, timeout=5)
    name, repositories = source.get("name"), source.get("repositories")
    if (not isinstance(name, str) or not 1 <= len(name) <= 120 or not isinstance(repositories, list)
            or len(repositories) > 16 or not all(isinstance(item, str) and SHA256.fullmatch(item) for item in repositories)):
        raise code._refuse(502, "bridge", BAD_PROJECT)
    folders = {(row["agent"], row["root"], row["name_key"]): row["grp"] for row in copies if row["root"] is not None}
    projects = {(row["agent"], row["project"]): row["grp"] for row in copies if row["project"] is not None}
    names = {}
    for row in copies:
        names.setdefault(row["grp"], []).append(row)
    shared = {tuple(row) for row in state.DB.execute(
        "SELECT m.agent_id, m.project FROM project_members m JOIN agents a ON a.id=m.agent_id WHERE a.user_id=?",
        (uid,))}
    parallel = asyncio.Semaphore(4)

    async def inspect(agent):
        target = agent["id"]
        result = {"id": target, "computer": agent["name"], "items": []}
        if target not in bridge.LINKS:
            return {**result, "state": "offline"}
        if not _can_discover(target):
            return {**result, "state": "unsupported"}
        async with parallel:
            try:
                data = await code.open_without_pin(request, agent, lambda: _ask(
                    request, target, "mirror_candidates", name=name, repositories=repositories,
                    passive=True, timeout=25))
            except HTTPException as error:
                reason = error.detail.get("code")
                stage = ("locked" if reason in ("closed", "pin_needed", "pin_locked")
                         else "offline" if reason == "offline" else "error")
                return {**result, "state": stage}
        return {**result, "state": "ready", "complete": data.get("complete") is True,
                "items": _candidates(data, target, folders, projects, names, shared, own)}

    devices = await asyncio.gather(*(inspect(agent) for agent in agents))
    _owner(request, aid, pid)
    return {"available": True, "devices": devices}


class _Comparison(NamedTuple):
    result: dict
    to: dict
    raw: dict  # манифест текущей копии до приведения к платформе назначения — состояние источника пары
    entries: dict
    current: dict | None
    updates: dict
    remove: list
    pair: mirror_groups.Pair
    exclude: dict
    copy: int  # id другой копии (после дописывания адреса строка могла смениться)
    platform: str | None
    source_platform: str | None
    revisions: dict | None


async def _compare(request, mine, other, background=False, *, automatic=False):
    """Сверка пары «текущая копия `mine` → другая копия `other`»."""
    aid, pid = mine["agent"], mine["project"]
    other, location = await _address(request, other, background)
    if other["grp"] != mine["grp"] or other["id"] == mine["id"]:
        raise _gone()
    destination = other["agent"]
    to = {"root": other["root"], "name": location["name"]}
    exclude = _exclude(mine["grp"], (aid, destination))
    pair = mirror_groups.pair(mine["id"], other["id"])
    peer = bridge.LINKS.get(destination)
    revisions_option = {"revisions": True} if peer and peer.hello.get(REVISIONS_CAP) is True else {}
    known = mirror_groups.file_revisions(other["id"]) if revisions_option else {}
    # Прошлый хеш не отличает отставшую копию от намеренного отката. Это допустимая подсказка только в ручном
    # плане, который владелец видит до записи. После хода сравниваем с последним состоянием именно этой пары.
    held = None if automatic else mirror_groups.held_blobs(mine["id"])
    source, target = await asyncio.gather(
        _listed(request, aid, "mirror_scan", project=pid, background=background, **exclude, **_reasons(aid)),
        _listed(request, destination, "mirror_destination", background=background, **to, **exclude,
                **_reasons(destination), **revisions_option))
    project = _pid(target)
    _private_destination(destination, project)
    link, from_link = bridge.LINKS.get(destination), bridge.LINKS.get(aid)
    if link is None or from_link is None:
        raise code._refuse(409, "offline", "компьютер не на связи")
    platform = link.hello.get("platform")
    source_platform = from_link.hello.get("platform")

    def compare_trees():
        reasons = {}
        raw = _entries(source, reasons=reasons)
        entries = _portable(dict(raw), platform, source_platform)
        revisions = {} if revisions_option else None
        current = _entries(target, missing=True, reasons=reasons, revisions=revisions)
        revised = {path for path, entry in (current or {}).items()
                   if revisions is not None and entry[0] == "file"
                   and (path not in revisions or revisions[path] != known.get(path))}
        updates, remove, changes, conflicts, skipped = _plan(entries, current, pair.state_y,
                                                             windows=platform == "win32",
                                                             held=mirror_groups.held_from(held) if held is not None else None,
                                                             revised=revised)
        marker = pair.mark if pair.state_y is not None and (updates or remove) else None
        token = _digest([mine["id"], aid, pid, other["id"], to, project, pair.synced, marker,
                         entries, current, revisions])
        result = {"plan": token, "exists": current is not None, "project": project,
                  "changes": changes, "conflicts": conflicts, "skipped": skipped, "deletions": len(remove),
                  "bytes": sum(info[2] for info in updates.values()), "reasons": reasons}
        return _Comparison(result, to, raw, entries, current, updates, remove, pair, exclude, other["id"],
                           platform, source_platform, revisions)

    comparison = await asyncio.to_thread(compare_trees)
    _owner(request, aid, pid, background)
    _check_address(mine)
    _check_address(other)
    if other["project"] != project:
        with _transaction():
            if mirror_groups.get(other["id"]) is not None:
                # Слияние строк одной папки может оставить другую строку: пара после передачи — на неё.
                comparison = comparison._replace(copy=mirror_groups.place(other["id"], project=project))
    return comparison


def _batches(updates):
    reads = []
    left = CHUNK
    for path, (kind, _, size, _) in updates.items():
        if kind != "file":
            continue
        offset = 0
        while True:
            if len(reads) == 128 or left == 0:
                yield reads
                reads, left = [], CHUNK
            count = min(size - offset, left)
            reads.append([path, offset, count])
            offset += count
            left -= count
            if offset == size:
                break
    if reads:
        yield reads


def _states(comparison, updates, remove):
    """Оба состояния пары после отправки. Пути плана, не применённые в копии (оставленные, пропущенные), сохраняют
    прежнее состояние источника: иначе обратная отправка молча заменила бы правку источника."""
    applied = set(updates) | set(remove)
    pending = {change[0] for change in comparison.result["changes"]} - applied
    return (_source_state(comparison.raw, comparison.pair.state_x, pending),
            _next_baseline(comparison.entries, comparison.current, comparison.pair.state_y, updates, remove))


async def _record(x, y, state_x, state_y, synced, *, first=False, revisions=None, addresses=()):
    """Записать синхронизацию X → Y (`first` — первая сверка совпадающих копий, `mirror_groups.seal`). Блобы чтутся и
    пишутся на цикле событий, разбор и шифрование — в потоке; если за это время другая передача той же копии успела
    записать своё — посчитать заново (последняя попытка — целиком на цикле)."""
    for _ in range(3):
        snap = mirror_groups.snapshot(x, y)
        blobs = await asyncio.to_thread(mirror_groups.compute, snap, state_x, state_y)
        with _transaction():
            for row in addresses:
                _check_address(row)
            saved = mirror_groups.commit(x, y, snap, blobs, synced, only_new=first)
            if saved:
                mirror_groups.save_file_revisions(y, revisions)
            if saved is not None:
                return
    with _transaction():
        for row in addresses:
            _check_address(row)
        snap = mirror_groups.snapshot(x, y)
        if mirror_groups.commit(x, y, snap, mirror_groups.compute(snap, state_x, state_y), synced, only_new=first):
            mirror_groups.save_file_revisions(y, revisions)


async def _sync(request, mine, other, selected, progress, comparison=None):
    """Передача по плану `selected`; `comparison` — уже готовая сверка (синхронизация после хода)."""
    aid, pid, destination = mine["agent"], mine["project"], other["agent"]
    ticket = secrets.token_hex(16)
    started = False
    applied_revisions = {}
    try:
        if comparison is None:
            comparison = await _compare(request, mine, other, background=True)
        plan, to, exclude = comparison.result, comparison.to, comparison.exclude
        if plan["plan"] != selected.plan:
            raise code._refuse(409, "conflict", "проект или зеркало изменились — обновите сравнение")
        updates, remove = await asyncio.to_thread(_selection, plan, selected, comparison.updates, comparison.remove)
        progress.update(bytes=0, total=sum(info[2] for info in updates.values()))
        if updates or remove or comparison.current is None:
            started = True
            await _ask(request, destination, "mirror_begin", ticket=ticket, background=True, **to)
            for reads in _batches(updates):
                data = await _ask(request, aid, "mirror_read", project=pid, reads=reads, background=True)
                chunks = data.get("chunks")
                if (not isinstance(chunks, list) or len(chunks) != len(reads) or
                        any(not isinstance(chunk, list) or len(chunk) != 3 or chunk[:2] != read[:2]
                            or not isinstance(chunk[2], str) or len(chunk[2]) != ((read[2] + 2) // 3) * 4
                            for chunk, read in zip(chunks, reads))):
                    raise code._refuse(502, "bridge", "мост вернул неверный блок файла")
                await _ask(request, destination, "mirror_chunk", ticket=ticket, chunks=chunks, background=True)
                progress["bytes"] += sum(read[2] for read in reads)
            latest = await _listed(request, aid, "mirror_scan", project=pid, background=True, **exclude,
                                   **_reasons(aid))
            fresh = await asyncio.to_thread(
                lambda: _portable(_entries(latest), comparison.platform, comparison.source_platform))
            if fresh != comparison.entries:
                raise code._refuse(409, "conflict", "исходный проект изменился во время передачи — обновите сравнение")
            expected = await asyncio.to_thread(_digest, comparison.current)
            _private_destination(destination, plan["project"])
            options = {"revisions": True} if comparison.revisions is not None else {}
            response = await _ask(request, destination, "mirror_apply", ticket=ticket, expected=expected,
                                  updates=updates, remove=remove, background=True, **to, **exclude, **options)
            reported = response.get("revisions")
            if options and isinstance(reported, dict):
                applied_revisions = {path: stamp for path, stamp in reported.items() if path in updates
                                     and updates[path][0] == "file" and isinstance(stamp, str) and REVISION.fullmatch(stamp)}
            started = False
        state_x, state_y = await asyncio.to_thread(_states, comparison, updates, remove)
        changed = {row[0] for row in comparison.result["changes"]}
        observed = {path: value for path, value in (comparison.revisions or {}).items()
                    if path in state_y and path not in changed}
        await _record(mine["id"], comparison.copy, state_x, state_y, clock.NOW(), revisions=observed | applied_revisions)
        progress["state"] = "done"
    except HTTPException as error:
        progress.update(state="failed", error=error.detail)
    except (InvalidToken, ValueError, OSError, sqlite3.Error) as error:
        log.warning("зеркало %d→%d: %s", mine["id"], other["id"], type(error).__name__)
        progress.update(state="failed", error={"code": "mirror", "message": "Не удалось синхронизировать зеркало"})
    finally:
        try:
            if started:
                await _ask(request, destination, "mirror_abort", ticket=ticket, timeout=5, background=True)
        except HTTPException:
            pass
        finally:
            _release(destination)


@router.get("")
async def list_mirrors(aid: int, pid: str, request: Request):
    _owner(request, aid, pid)
    return _listing(aid, pid)


@router.post("/locate")
async def locate(aid: int, pid: str, request: Request):
    """Уточнить адреса прежних копий и проверить папки других компьютеров при открытии окна."""
    _owner(request, aid, pid)
    if aid in bridge.LINKS:
        await _locate(request, aid)
    listing = _listing(aid, pid)
    agents = [_agent(agent) for agent in dict.fromkeys(item["destination"] for item in listing["items"])]
    inventories = await _inventories(request, [agent for agent in agents if agent is not None])
    _owner(request, aid, pid)
    listing = _listing(aid, pid)
    for item in listing["items"]:
        row = _copy(item["id"])
        item["folder_state"], item["suggested"] = _status(row, item, inventories)
    return listing


def _attach(uid, aid, pid, found, body, project, folder):
    """Решение добавления по свежему чтению (внутри `mirror_groups.transaction()`): H — копия выбранной папки,
    C — текущая копия. (id копии папки, id текущей копии, id снятой прежней копии или None)."""
    current = mirror_groups.find(aid, pid)
    if current is None and found is not None:
        current = _at(aid, found["root"], found["name"])  # та же папка — уже копия (перенос: без `pid`)
    if current is not None and found is not None:
        current = mirror_groups.get(mirror_groups.place(current["id"], project=pid, **found))
    if current is None and found is None:
        raise code._refuse(409, "conflict", CHANGED)
    held = _at(body.destination, body.root, body.name, project)
    if held is not None:
        held = mirror_groups.get(mirror_groups.place(held["id"], project=project, root=body.root, name=body.name,
                                                     folder=folder))
        if current is not None:  # слияние строк папки могло слить и группы
            current = mirror_groups.get(current["id"])
    if held is not None and current is not None and held["grp"] == current["grp"]:
        raise code._refuse(409, "exists", "эта папка уже зеркало этого проекта")
    if held is None:
        there = next((row for row in mirror_groups.members(current["grp"]) if row["agent"] == body.destination),
                     None) if current is not None else None
        if there is not None:
            raise code._refuse(409, "exists", "на этом компьютере уже есть копия проекта", **_named(there))
        if current is None:
            current = mirror_groups.get(mirror_groups.add(mirror_groups.create_group(uid), aid, pid, **found))
        hid = mirror_groups.add(current["grp"], body.destination, project, body.root, body.name, folder)
        log.info("зеркало: копия %d в группе %d", hid, current["grp"])
        return hid, current["id"], None
    group = mirror_groups.members(held["grp"])
    if not body.join:
        raise code._refuse(409, "grouped", "папка уже входит в группу копий",
                           computers=_computers(group, held["agent"]))
    if current is None:
        former = next((row for row in group if row["agent"] == aid), None)
        if former is not None:
            if not body.replace:
                raise code._refuse(409, "exists", "в группе уже есть прежняя копия этого компьютера", former=True,
                                   **_named(former))
            if aid in TRANSFERS:
                raise code._refuse(409, "busy", BUSY)
            mirror_groups.remove(former["id"], prune=False)
        cid = mirror_groups.add(held["grp"], aid, pid, **found)
        log.info("зеркало: копия %d в группе %d", cid, held["grp"])
        return held["id"], cid, former["id"] if former is not None else None
    clash = mirror_groups.clashes(held["grp"], current["grp"])
    if clash:
        raise code._refuse(409, "conflict", "в обеих группах есть копии на одном компьютере — отвяжите лишнюю",
                           computers=clash)
    mirror_groups.merge(held["grp"], current["grp"])
    log.info("зеркало: группа %d слита с %d", current["grp"], held["grp"])
    return held["id"], current["id"], None


@router.post("", status_code=201)
async def create(aid: int, pid: str, request: Request):
    _owner(request, aid, pid)
    body = await _body(request, Destination)
    if body.destination == aid or "/" in body.name or body.name.startswith("."):
        raise code._refuse(422, "invalid", "выберите другой компьютер и имя папки проекта")
    current = mirror_groups.find(aid, pid)
    found = None
    if current is None or current["root"] is None:
        # Первое зеркало проекта: текущая копия становится адресуемой как назначение для остальных.
        code.require_capability(aid, GROUPS_CAP)
        found = _identity(await _ask(request, aid, "mirror_identity", project=pid, timeout=25))
        if found is None:
            raise code._refuse(502, "bridge", BAD_PROJECT)
    else:
        await _ask(request, aid, "mirror_read", project=pid, reads=[])
    metadata_only = _can_discover(body.destination)
    flags = {"metadata_only": True} if metadata_only else {}
    target = await _listed(request, body.destination, "mirror_destination", root=body.root, name=body.name, **flags)
    folder, project = target.get("folder"), _pid(target)
    if not isinstance(folder, str) or not 1 <= len(folder) <= 4096:
        raise code._refuse(502, "bridge", BAD_DESTINATION)
    exists = target.get("exists") is True if metadata_only else target.get("entries") is not None
    if body.existing and not exists:
        raise code._refuse(404, "not_found", "найденная папка больше недоступна — обновите поиск")
    _private_destination(body.destination, project)
    _owner(request, aid, pid)
    try:
        with _transaction():
            hid, cid, former = _attach(request.state.user.id, aid, pid, found, body, project, folder)
    except sqlite3.IntegrityError:
        raise code._refuse(409, "exists", "эта папка уже назначена зеркалом") from None
    if former is not None:
        _forget()
        log.info("зеркало: прежняя копия %d заменена %d", former, cid)
    return _item(mirror_groups.get(cid), _copy(hid))


def _preview_exclusions(entries, prior, proposed, windows):
    from fnmatch import fnmatchcase

    def matches(path, pattern):
        if path.split("/", 1)[0].casefold() == ".git":
            return False
        if windows:
            path, pattern = path.casefold(), pattern.casefold()
        parts = path.split("/")
        expected = pattern.removeprefix("**/").split("/")
        return ((len(parts) >= len(expected) if pattern.startswith("**/") else len(parts) == len(expected))
                and all(fnmatchcase(part, wanted) for part, wanted in zip(parts[-len(expected):], expected)))

    def excluded(policy):
        exact, patterns = policy
        ignored, used = set(), set()
        for path in sorted(entries):
            if path in exact:
                used.add(path)
            hits = {p for p in patterns if matches(path, p)}
            used.update(hits)
            if path in exact or hits or path.rpartition("/")[0] in ignored:
                ignored.add(path)
        return {p for p in ignored if entries[p][0] not in ("dir", "skip")}, sorted(set(exact + patterns) - used)

    old, _ = excluded(prior)
    new, unused = excluded(proposed)
    return {"added": len(new - old), "returned": len(old - new), "unused": unused,
            "examples": sorted(new - old)[:4], "restored": sorted(old - new)[:4]}


async def _preview_group(request, mine, proposed):
    prior = mirror_groups.exclusion_policy(mine["grp"])
    async def preview(row):
        agent = row["agent"]
        result = {"computer": row["computer"]}
        try:
            if row["project"]:
                data = await _listed(request, agent, "mirror_scan", project=row["project"], passive=True)
            else:
                data = await _listed(request, agent, "mirror_destination", root=row["root"], name=_where(row)["name"], passive=True)
                _private_destination(agent, _pid(data))
            link = bridge.LINKS.get(agent)
            if link and data.get("entries") is not None:
                result.update(await asyncio.to_thread(_preview_exclusions, _entries(data), prior, proposed,
                                                      link.hello.get("platform") == "win32"))
            else:
                result["unavailable"] = True
        except (HTTPException, InvalidToken):
            result["unavailable"] = True
        return result

    return {"copies": await asyncio.gather(*(preview(row) for row in mirror_groups.members(mine["grp"])))}


@router.put("/exclude")
async def set_exclude(aid: int, pid: str, request: Request, preview: bool = False):
    """Общие пути и шаблоны исключений группы. Мост сохраняет исключённое в обеих копиях и переносит `.git` целиком."""
    _owner(request, aid, pid)
    mine = mirror_groups.find(aid, pid)
    if mine is None:
        raise _gone()
    body = await _body(request, Exclusions, 4096 + 2 * EXCLUDE_MAX * (code.PATH_MAX + 8))
    exclude = list(dict.fromkeys(code.check_path(path.strip("/")) for path in body.exclude if path.strip("/")))
    if any(path.split("/")[0].casefold() == ".git" for path in exclude):
        raise code._refuse(422, "invalid", "каталог .git переносится целиком")
    patterns = None if body.patterns is None else list(dict.fromkeys(code.check_path(pattern) for pattern in body.patterns))
    if patterns and any(not pattern or any(char in pattern for char in "[]:")
                        or "**" in pattern.removeprefix("**/") or not pattern.removeprefix("**/") for pattern in patterns):
        raise code._refuse(422, "invalid", "недопустимый шаблон исключения")
    if preview:
        if _listing(aid, pid).get("exclude_reenter"):
            raise code._refuse(409, "reenter", REENTER)
        return await _preview_group(request, mine, (exclude, patterns or []))
    agents = list(dict.fromkeys(row["agent"] for row in mirror_groups.members(mine["grp"])))
    if any(agent in TRANSFERS for agent in agents):
        raise code._refuse(409, "busy", BUSY)
    if exclude:
        for agent in agents:
            code.require_capability(agent, EXCLUDE_CAP)
    if patterns:
        for agent in agents:
            code.require_capability(agent, PATTERNS_CAP)
    with _transaction():
        if (mine := mirror_groups.find(aid, pid)) is not None:
            mirror_groups.set_exclusions(mine["grp"], exclude, patterns)
    return _listing(aid, pid)


@router.get("/{cid}")
async def get(aid: int, pid: str, cid: int, request: Request):
    mine, other = _pair(request, aid, pid, cid)
    return _item(mine, _copy(other["id"]))


@router.post("/{cid}/compare")
async def compare(aid: int, pid: str, cid: int, request: Request):
    mine, other = _pair(request, aid, pid, cid)
    comparison = await _compare(request, mine, other)
    if (comparison.pair.state_y is None and comparison.current is not None
            and not comparison.updates and not comparison.remove):
        # Первая сверка совпадающих копий фиксирует оба состояния пары.
        addressed = _copy(comparison.copy)
        state_y = await asyncio.to_thread(_next_baseline, comparison.entries, comparison.current, None, {}, [])
        _owner(request, aid, pid)
        await _record(mine["id"], comparison.copy, comparison.raw, state_y, None, first=True,
                      revisions=comparison.revisions, addresses=(mine, addressed))
    elif (comparison.revisions is not None and not comparison.updates and not comparison.remove
          and comparison.current == comparison.pair.state_y
          and mirror_groups.pair(mine["id"], comparison.copy).mark == comparison.pair.mark):
        mirror_groups.save_file_revisions(comparison.copy, comparison.revisions)
    return comparison.result


@router.post("/{cid}/diff")
async def file_diff(aid: int, pid: str, cid: int, request: Request):
    mine, other = _pair(request, aid, pid, cid)
    body = await _body(request, FileDiff)
    path = code.check_path(body.path)
    other, location = await _address(request, other)

    async def text(agent, op, **args):
        try:
            result = await _ask(request, agent, op, path=path, **args)
        except HTTPException as error:
            if error.status_code == 404 and not error.detail.get("computer"):
                return None
            raise
        value = result.get("text")
        if not isinstance(value, str) or len(value) > 128 * 1024:
            raise code._refuse(413, "too_large", "файл слишком велик для просмотра разницы")
        return value

    before, after = await asyncio.gather(
        text(other["agent"], "mirror_text", root=other["root"], name=location["name"]),
        text(aid, "read", project=pid))
    if before is None and after is None:
        raise code._refuse(404, "not_found", "файл больше не существует")
    return {"before": before or "", "after": after or ""}


@router.post("/{cid}/sync", status_code=202)
async def sync(aid: int, pid: str, cid: int, request: Request):
    _pair(request, aid, pid, cid)
    selected = await _body(request, Sync, 4096 + 8 * MAX_ENTRIES)
    mine, other = _pair(request, aid, pid, cid)
    destination = other["agent"]
    if destination in TRANSFERS or len(TRANSFERS) >= 4:
        raise code._refuse(409, "busy", "уже выполняется передача зеркала — дождитесь окончания")
    progress = _started(mine, other)
    TRANSFERS[destination] = asyncio.create_task(_sync(request, mine, other, selected, progress))
    return progress


def _started(mine, other, **extra):
    """Ход новой передачи в `RESULTS`; полон — уходит один законченный."""
    progress = {"state": "running", **extra}
    if len(RESULTS) >= 128:
        for key, value in RESULTS.copy().items():
            if value["state"] != "running":
                del RESULTS[key]
                break
    RESULTS[(mine["id"], other["id"])] = progress
    return progress


@router.delete("/{cid}", status_code=204)
async def unlink(aid: int, pid: str, cid: int, request: Request):
    """Только настройка: папка копии остаётся. Осталась одна копия — группа удаляется с ней и с исключениями."""
    _, other = _pair(request, aid, pid, cid)
    if _copy_busy(other):
        raise code._refuse(409, "busy", BUSY)
    with _transaction():
        mirror_groups.remove(other["id"])
    _forget()
    log.info("зеркало: копия %d отвязана", other["id"])
    return Response(status_code=204)


# ---- синхронизация после хода ----------------------------------------------------

#: push о различиях после хода (вид `service`): только «компьютер · проект» и имя компьютера копии, без файлов
DIFFERS = {"ru": "{0}: копия на «{1}» отличается — после хода не отправлено, откройте сравнение",
           "en": "{0}: the copy on “{1}” differs; not sent after the turn, open the comparison"}


def after_turn(request: Request, aid: int, pid: str, place: str, *, expired=False) -> None:
    """Успешный ход владельца в проекте `pid` (`bridge.deliver`, запрос хода — `bridge.TURN_REQUESTS`): копия с флажком
    `auto` сравнивается с каждой другой копией группы той же сессией, что начала ход, фоном и без открытой страницы
    (как ручная передача: блокировка экрана не мешает; выход, отключение учётки и отзыв компьютера — обрывают).
    Просьбы мостам — фоновые (`X-Studio-Passive`): срок PIN не продлевают. Применяется только план без локальных
    изменений копии относительно последней синхронизации пары, без удалений и не в отсутствующую копию;
    иначе — ход `differs` и push вида `service`. Копия,
    в которую уже идёт передача, пропускается."""
    mine = mirror_groups.find(aid, pid)
    if mine is None or not (mine["auto"] or mine["review_after_turn"]):
        return
    try:
        project_access.owner(request, aid)
    except HTTPException:
        return
    live = code._session_open(request.state.digest, True)
    background = Request({**request.scope, "headers": [*request.scope["headers"], (b"x-studio-passive", b"1")]})
    for other in mirror_groups.members(mine["grp"]):
        destination = other["agent"]
        if other["id"] == mine["id"] or destination in TRANSFERS or len(TRANSFERS) >= 4:
            continue
        progress = _started(mine, other, auto=True)
        if expired or not live:
            progress.update(state="failed", error={"code": "closed", "message":
                "Срок автоматической сверки истёк" if expired else "Сессия исходного хода завершена"})
            continue
        TRANSFERS[destination] = asyncio.get_running_loop().create_task(
            _auto(background, mine, other, progress, place))


def _release(destination):
    if TRANSFERS.get(destination) is asyncio.current_task():
        del TRANSFERS[destination]


async def _auto(request, mine, other, progress, place):
    try:
        await _auto_compare(request, mine, other, progress, place)
    except BaseException:
        progress.update(state="failed", error={"code": "mirror", "message": "Синхронизация прервана"})
        raise
    finally:
        _release(other["agent"])


async def _auto_compare(request, mine, other, progress, place):
    destination = other["agent"]
    agent = state.DB.execute("SELECT id, name, user_id, has_pin FROM agents WHERE id=?", (destination,)).fetchone()
    source = state.DB.execute("SELECT id, name, user_id, has_pin FROM agents WHERE id=?", (mine["agent"],)).fetchone()
    try:
        if agent is None or source is None:
            raise _gone()
        # закрылся за долгий ход (простой) компьютер без PIN — открыть именно его, и при запертой студии
        comparison = await code.open_without_pin(request, source, lambda: code.open_without_pin(
            request, agent, lambda: _compare(request, mine, other, background=True, automatic=True), while_locked=True),
            while_locked=True)
    except HTTPException as error:
        progress.update(state="failed", error=error.detail)
        return
    except (InvalidToken, ValueError, OSError, sqlite3.Error) as error:
        log.warning("зеркало %d→%d после хода: %s", mine["id"], other["id"], type(error).__name__)
        progress.update(state="failed", error={"code": "mirror", "message": "Не удалось синхронизировать зеркало"})
        return
    plan = comparison.result
    source_copy = mirror_groups.get(mine["id"])
    if source_copy is None or not (source_copy["auto"] or source_copy["review_after_turn"]):
        progress.update(state="done")
        return
    review = bool(mine["review_after_turn"] or source_copy["review_after_turn"])
    differs = comparison.updates or comparison.remove or not plan["exists"]
    if review and not differs:
        progress.update(state="reviewed")
        return
    if review or plan["conflicts"] or plan["deletions"] or not plan["exists"]:
        progress.update(state="differs")
        log.info("зеркало %d→%d: после хода есть различия", mine["id"], other["id"])
        push.notify_later(request.state.user.id,
                          {lang: words.format(place, agent["name"]) for lang, words in DIFFERS.items()},
                          f"code/{mine['agent']}/{mine['project']}", f"mirror-{mine['id']}-{other['id']}", kind="service")
        return
    await _sync(request, mine, other, Sync(plan=plan["plan"]), progress, comparison)


# ---- все зеркала учётки («Настройки» → «Агенты») ---------------------------------------

def _own_copy(request, cid):
    """Копия своего компьютера; чужая или исчезнувшая — 404 `gone`."""
    row = _copy(cid)
    if row is None:
        raise _gone()
    try:
        project_access.owner(request, row["agent"])
    except HTTPException:
        raise _gone() from None
    return row


def _place_of(row):
    """`{name, folder}` копии для списка; нечитаемо — `reenter`, ещё неизвестно — `unknown`."""
    try:
        location = mirror_groups.location(row)
    except InvalidToken:
        return {"name": None, "folder": None, "reenter": True}
    return location if location is not None else {"name": None, "folder": None, "unknown": True}


def _agent(aid):
    row = state.DB.execute("SELECT id, name, user_id, has_pin FROM agents WHERE id=?", (aid,)).fetchone()
    if row is None:
        raise HTTPException(404, {"code": "not_found", "message": "компьютер не найден"})
    return row


async def _catalog(request, agent):
    aid = agent["id"]
    data = await code.open_without_pin(request, agent, lambda: code.ask(
        request, aid, "projects", refresh=True, quiet=True, passive=True, reply_timeout=10))
    items = data.get("items")
    if not isinstance(items, list) or any(not isinstance(i, dict) or not isinstance(i.get("pid"), str)
                                          or not code.PID_RE.fullmatch(i["pid"]) for i in items):
        raise code._refuse(502, "bridge", BAD_PROJECT)
    # Прежние мосты не сообщают о частичном каталоге.
    return {i["pid"]: i for i in items}, data.get("complete", True) is True


async def _inventories(request, agents):
    parallel = asyncio.Semaphore(4)

    async def one(agent):
        async with parallel:
            try:
                return await _catalog(request, agent)
            except HTTPException as error:
                reason = error.detail.get("code")
                return "locked" if reason in ("closed", "pin_needed", "pin_locked") else (
                    "offline" if reason == "offline" else "unknown")

    return dict(zip((agent["id"] for agent in agents), await asyncio.gather(*(one(agent) for agent in agents))))


def _path_api(aid):
    link = bridge.LINKS.get(aid)
    return ntpath if link is not None and link.hello.get("platform") == "win32" else posixpath


def _copy_state(row, place, inventory):
    """Статус адреса, а не только pid: старый pid может указывать на папку в другом корне."""
    if isinstance(inventory, str):
        return inventory
    items, complete = inventory
    if place.get("reenter"):
        return "unknown"
    name, folder = place["name"], place["folder"]
    project = row["project"]
    current = items.get(project)
    if name and folder:
        path = _path_api(row["agent"])
        expected = path.normcase(path.normpath(path.join(folder, name)))
        actual = current.get("dir") if current is not None else None
        if current is not None and (not isinstance(actual, str) or path.normcase(path.normpath(actual)) == expected):
            return "present"
        if any(isinstance(actual := item.get("dir"), str) and path.normcase(path.normpath(actual)) == expected
               for item in items.values()):
            return "present"
    elif current is not None:
        return "present"
    elif project is None:
        return "unknown"
    return "missing" if complete else "partial"


def _choices(row, place, items):
    """Свободные проекты того же компьютера. Совпадение имени — подсказка, адрес выбирает владелец."""
    aid = row["agent"]
    reserved = {r[0] for r in state.DB.execute("SELECT project FROM mirror_copies WHERE agent=? AND id<>?"
                                              " UNION SELECT project FROM project_members WHERE agent_id=?",
                                              (aid, row["id"], aid))}
    name = place.get("name")
    path = _path_api(aid)
    for project, item in items.items():
        folder = item.get("dir")
        if project in reserved or not isinstance(folder, str) or not 1 <= len(folder) <= 4096:
            continue
        actual = path.basename(folder)
        if actual:
            yield {"project": project, "folder": folder,
                   "match": "name" if name and actual.casefold() == name.casefold() else None}


def _status(row, place, inventories):
    inventory = inventories.get(row["agent"], "unknown")
    folder_state = _copy_state(row, place, inventory)
    suggested = folder_state == "missing" and any(item["match"] == "name" for item in
                                                   _choices(row, place, inventory[0]))
    return folder_state, suggested


async def _peer_repositories(request, row):
    """Хеши remotes одной доступной копии группы. PIN другого компьютера не запрашивается."""
    for peer in mirror_groups.members(row["grp"]):
        aid = peer["agent"]
        if aid == row["agent"] or peer["project"] is None or not _can_discover(aid):
            continue
        try:
            data = await code.open_without_pin(request, _agent(aid), lambda: _ask(
                request, aid, "mirror_identity", project=peer["project"], passive=True, timeout=5))
        except HTTPException:
            continue
        repos = data.get("repositories")
        if isinstance(repos, list) and 0 < len(repos) <= 16 and all(
                isinstance(repo, str) and SHA256.fullmatch(repo) for repo in repos):
            return repos
    return []


@all_router.get("")
async def all_mirrors(request: Request):
    """Все копии компьютеров учётки (компьютер → проект → остальные копии группы): адрес, флажок `auto`,
    «проекта больше нет» (`missing`) по ответу моста, у остальных копий — время синхронизации с этой и ход передачи."""
    uid = request.state.user.id
    agents = state.DB.execute(
        "SELECT id, name, user_id, has_pin FROM agents WHERE user_id=? AND id IN (SELECT agent FROM mirror_copies)"
        " ORDER BY id", (uid,)).fetchall()
    inventories = await _inventories(request, agents)
    if not code._session_open(request.state.digest):
        raise code._refuse(409, "closed", "Сеанс Студии закрыт")
    rows = state.DB.execute(
        f"SELECT {mirror_groups.COPY_COLUMNS}, a.name AS computer FROM mirror_copies c JOIN agents a ON a.id=c.agent"
        " JOIN mirror_groups g ON g.id=c.grp WHERE a.user_id=? AND g.user_id=? ORDER BY a.id, c.id", (uid, uid)).fetchall()
    groups = {}
    for row in rows:
        groups.setdefault(row["grp"], []).append(row)
    items = []
    for row in rows:
        place = _place_of(row)
        folder_state, suggested = _status(row, place, inventories)
        peers = [{"id": peer["id"], "computer": peer["computer"], "online": peer["agent"] in bridge.LINKS,
                  **_place_of(peer), "synced": mirror_groups.synced(row["id"], peer["id"]),
                  "job": RESULTS.get((row["id"], peer["id"]))} for peer in groups[row["grp"]] if peer["id"] != row["id"]]
        items.append({"id": row["id"], "agent": row["agent"], "computer": row["computer"],
                      "online": row["agent"] in bridge.LINKS, "project": row["project"], **place,
                      "auto": bool(row["auto"]), "review": bool(row["review_after_turn"]),
                      "missing": folder_state == "missing", "folder_state": folder_state, "suggested": suggested,
                      "peers": peers})
    return {"items": items}


@all_router.get("/{cid}/folder")
async def copy_folders(cid: int, request: Request):
    row = _own_copy(request, cid)
    aid = row["agent"]
    code.require_capability(aid, GROUPS_CAP)
    inventory, complete = await _catalog(request, _agent(aid))
    place = _place_of(row)
    items = list(_choices(row, place, inventory))
    if _can_discover(aid) and items:
        repos = await _peer_repositories(request, row)
        if repos:
            try:
                data = await _ask(request, aid, "mirror_candidates", name=place["name"] or "project", repositories=repos,
                                  passive=True, timeout=25)
            except HTTPException as error:
                if error.detail.get("code") in ("closed", "pin_locked", "offline"):
                    raise
            else:
                raw = data.get("items")
                matches = {i["pid"] for i in (raw if isinstance(raw, list) else []) if isinstance(i, dict)
                           and isinstance(i.get("pid"), str) and i.get("match") == "repository"}
                for item in items:
                    if item["project"] in matches:
                        item["match"] = "repository"
    _own_copy(request, cid)
    if not code._session_open(request.state.digest):
        raise code._refuse(409, "closed", "Сеанс Студии закрыт")
    _check_address(row)
    return {"items": items, "complete": complete}


@all_router.put("/{cid}/folder")
async def set_copy_folder(cid: int, request: Request):
    body = await _body(request, CopyFolder)
    row = _own_copy(request, cid)
    aid = row["agent"]
    code.require_capability(aid, GROUPS_CAP)
    if _copy_busy(row):
        raise code._refuse(409, "busy", BUSY)
    found = _identity(await _ask(request, aid, "mirror_identity", project=body.project, timeout=10))
    if found is None:
        raise code._refuse(502, "bridge", BAD_PROJECT)
    metadata_only = _can_discover(aid)
    target = await _listed(request, aid, "mirror_destination", root=found["root"], name=found["name"], timeout=25,
                           **({"metadata_only": True} if metadata_only else {}))
    folder = target.get("folder")
    if _pid(target) != body.project or folder != found["folder"]:
        raise code._refuse(409, "conflict", CHANGED)
    if not (target.get("exists") is True if metadata_only else target.get("entries") is not None):
        raise code._refuse(404, "not_found", "найденная папка больше недоступна — обновите поиск")
    _own_copy(request, cid)
    with _transaction():
        _check_address(row)
        if _copy_busy(row):
            raise code._refuse(409, "busy", BUSY)
        _private_destination(aid, body.project)
        if state.DB.execute("SELECT 1 FROM mirror_copies WHERE agent=? AND id<>? AND"
                            " (project=? OR (root=? AND name_key=?))", (aid, cid, body.project, found["root"],
                                                                        mirror_groups.name_key(found["name"]))).fetchone():
            raise code._refuse(409, "exists", "эта папка уже назначена зеркалом")
        mirror_groups.place(cid, project=body.project, **found)
    for key in list(RESULTS):
        if cid in key:
            del RESULTS[key]
    log.info("зеркало: изменён адрес копии %d", cid)
    return {"id": cid, "project": body.project, "name": found["name"], "folder": folder}


@all_router.put("/{cid}/auto")
async def set_auto(cid: int, request: Request):
    """«Синхронизировать после хода» копии: после успешного хода в её проекте — в остальные копии группы."""
    body = await _body(request, Auto)
    row = _own_copy(request, cid)
    if any(key[0] == cid and job["state"] == "running" for key, job in RESULTS.items()):
        raise code._refuse(409, "busy", BUSY)
    if body.auto and body.review:
        raise code._refuse(422, "mirror", "выберите отправку или сверку после хода")
    state.DB.execute("UPDATE mirror_copies SET auto=?, review_after_turn=? WHERE id=?",
                     (int(body.auto), int(bool(body.review)), row["id"]))
    result = {"id": row["id"], "auto": body.auto}
    return result if body.review is None else result | {"review": body.review}


@all_router.delete("/{cid}", status_code=204)
async def unlink_copy(cid: int, request: Request):
    """Отвязать копию из общего списка — и копию проекта, которого больше нет (переименован или удалён): только
    настройка, папка остаётся. Идёт передача с её участием — 409 `busy`."""
    row = _own_copy(request, cid)
    if _copy_busy(row):
        raise code._refuse(409, "busy", BUSY)
    with _transaction():
        mirror_groups.remove(row["id"])
    _forget()
    log.info("зеркало: копия %d отвязана из общего списка", row["id"])
    return Response(status_code=204)


async def stop():
    tasks = list(TRANSFERS.values())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    TRANSFERS.clear()
    RESULTS.clear()
