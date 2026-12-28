"""Зеркала проекта — группа равноправных копий на мостах владельца (`mirror_groups`). Маршруты — от открытого
проекта (текущая копия): список остальных копий, сверка и отправка в выбранную; `all_router` — все зеркала учётки
(«Настройки» → «Агенты»): список, «синхронизировать после хода» и «Отвязать», в том числе копию исчезнувшего проекта.
После успешного хода в проекте копии с этим флажком сервер сам сравнивает её с остальными копиями (`after_turn`).
Содержимое файлов проходит только по каналу."""

import asyncio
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
from code_files import BAD_PATH
import clock
import mirror_groups
import project_access
import push
import state
from studio_native import core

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
WINDOWS_DEVICE = re.compile(core.WINDOWS_DEVICE, re.IGNORECASE)
WINDOWS_BAD = set(core.WINDOWS_BAD)
# Как `files.DEVICE` и `files.BAD_CHARS` моста (без `\`: его протокол не пропускает ни на одной ОС).
EXTERNAL_GIT = "Папка использует внешний каталог Git. Выберите основной репозиторий или отдельный клон."
TRANSFERS = {}  # id компьютера назначения → задача передачи
RESULTS = {}  # (id текущей копии, id другой копии) → ход передачи
TRANSFERS_MAX = 4
RESULTS_MAX = 128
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
    return core.mirror_get_copy(state.DB, cid, True)


def _at(agent, root, name, project=None):
    """Копия папки `root`/`name` (или проекта `project`) компьютера `agent`."""
    return core.mirror_find_copy(state.DB, agent, project, (root, mirror_groups.name_key(name)))


def _check_address(row):
    if not core.mirror_same_address(row, mirror_groups.get(row["id"])):
        raise code._refuse(409, "conflict", CHANGED)


def _copy_busy(row):
    return row["agent"] in TRANSFERS or core.mirror_running(RESULTS, row["id"], False)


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


def _item(mine, row):
    """Другая копия группы с точки зрения текущей `mine`. Адрес не расшифровать (сменился `STUDIO_DATA_KEY`) — без
    имени и папки, с `reenter`: список грузится, и копию можно отвязать; адрес ещё неизвестен (копия-источник
    прежнего зеркала) — `unknown`."""
    return core.mirror_peer(row, row["agent"] in bridge.LINKS, _place_of(row),
                            mirror_groups.synced(mine["id"], row["id"]), RESULTS.get((mine["id"], row["id"])))


def _listing(aid, pid):
    """Список без обращений к мостам (его берёт и цифра на кнопке). `pending` — у компьютера есть копии без `pid`
    или адреса, а текущая не найдена или без адреса: `locate` может их дописать."""
    mine = mirror_groups.find(aid, pid)
    try:
        policy = mirror_groups.exclusion_policy(mine["grp"]) if mine is not None else None
    except InvalidToken:
        policy = None
    return core.mirror_list_copies(state.DB, aid, mine, bridge.LINKS, RESULTS, _place_of, policy)


def _gone():
    """Копии (или группы) с этим id больше нет — отвязана или слита с другой строкой той же папки. Окно узнаёт
    отказ по признаку `gone`, а не по словам (их переводит страница), и перечитывает список."""
    return code._refuse(404, "not_found", NOT_FOUND, gone=True)


def _pair(request, aid, pid, cid):
    """(текущая копия, другая копия `cid` той же группы); иначе 404."""
    _owner(request, aid, pid)
    mine, other = mirror_groups.find(aid, pid), _copy(cid)
    if not core.mirror_pair_ok(mine, other):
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
    try:
        policy = core.mirror_policy(exclude, patterns, EXCLUDE_MAX)
    except ValueError as exc:
        raise code._refuse(409, "patterns", str(exc)) from None
    core.mirror_check_policy(agents, None, (exclude, patterns), (EXCLUDE_CAP, PATTERNS_CAP), code.require_capability)
    return policy


def _groups(aid):
    link = bridge.LINKS.get(aid)
    return bool(link and link.hello.get(GROUPS_CAP) is True)


def _reasons(aid):
    """Причины пропуска просим только у мостов с `hello.mirror_groups`: прежний мост поля не знает."""
    return {"reasons": True} if _groups(aid) else {}


def _forget():
    """Итоги передач копий, которых больше нет (отвязаны, слиты, сняты заменой)."""
    core.mirror_forget_results(state.DB, RESULTS, None)


def _identity(data):
    """`root`, `name`, `folder` копии из `mirror_identity`; проект не прямо в папке проектов — None."""
    try:
        return core.copy_identity(data)
    except ValueError:
        raise code._refuse(502, "bridge", BAD_PROJECT) from None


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
    try:
        entries = core.mirror_entries(entries, MAX_ENTRIES, code.PATH_MAX, SKIP_REASONS, reasons, revisions)
    except ValueError:
        raise code._refuse(502, "bridge", "мост вернул неверный список файлов") from None
    if ".git" in entries and entries[".git"] != DIR:
        raise code._refuse(409, "conflict", EXTERNAL_GIT)
    return entries


def _plan(source, destination, baseline, *, windows=False, held=None, revised=()):
    """`held` — `{путь: {(вид, значение, размер, режим)}}`: что источник уже держал на момент своих синхронизаций
    (`mirror_groups.held`). Запись копии из этого набора — не локальное изменение (правило 3)."""
    return core.mirror_plan(source, destination or {}, baseline or {}, windows, held or {}, revised)


def _portable(entries, platform, source_platform):
    try:
        return core.portable_entries(entries, platform, source_platform)
    except ValueError:
        raise code._refuse(409, "conflict", "в проекте есть пути, различающиеся только регистром") from None


def _selection(plan, selected, updates, remove):
    try:
        return core.mirror_selection(plan["changes"], selected.keep, selected.overwrite, updates, remove)
    except ValueError as exc:
        if str(exc) == "keep":
            raise code._refuse(422, "invalid", "выбранный файл нельзя оставить в копии") from None
        if str(exc) == "conflict":
            raise code._refuse(409, "conflict", "в зеркале есть локальные изменения", local=True) from None
        if str(exc) == "empty":
            raise code._refuse(422, "invalid", "в плане не осталось изменений") from None
        raise


def _source_state(raw, previous, pending):
    """Состояние источника пары: его манифест до приведения к платформе, а для путей, не применённых в копии
    (`pending`), — прежняя запись пары, если она есть."""
    return core.source_state(raw, previous or {}, pending)


def _next_baseline(source, current, previous, updates, remove):
    return core.next_baseline(source, current or {}, previous or {}, updates, remove)


def _private_destination(aid, project):
    if state.DB.execute("SELECT 1 FROM project_members WHERE agent_id=? AND project=? LIMIT 1",
                        (aid, project)).fetchone() is not None:
        raise code._refuse(409, "conflict", "папка назначения открыта другим пользователям Студии")


def _can_discover(aid):
    link = bridge.LINKS.get(aid)
    return bool(link and link.hello.get("project_mirror") and link.hello.get(DISCOVERY_CAP))


async def _fill(request, row, **ask):
    """Дописать неизвестное о копии по ответу её моста: копии-источнику прежнего зеркала — адрес
    (`mirror_identity`), копии-назначению — `pid` (`mirror_destination`). id оставшейся строки или None."""
    aid = row["agent"]
    op, fields = core.mirror_discovery_query(row, _can_discover(aid), _where)
    data = await _ask(request, aid, op, **fields, **ask)
    update = _identity(data) if op == "mirror_identity" else {"project": _pid(data)}
    if update is None:
        raise code._refuse(502, "bridge", BAD_PROJECT)
    with _transaction():
        try:
            return core.mirror_resolution(state.DB, row, update, mirror_groups.place)
        except ValueError as exc:
            if str(exc) != "changed":
                raise
            raise code._refuse(409, "conflict", CHANGED) from None


async def _locate(request, aid):
    """Копии компьютера без `pid` или адреса (перенос прежних зеркал) — по ответам его моста. Отказ по одной копии
    не прерывает остальные; адрес копии-источника умеет назвать только мост с `mirror_groups`."""
    for row in mirror_groups.unlocated(aid, names=_groups(aid), projects=_can_discover(aid)):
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
    # Компьютеры, где копия группы уже есть, не опрашиваются: вторую копию туда не добавить.
    agents, own, groups = core.mirror_discovery(state.DB, uid, aid, pid, destination)
    if not agents:
        return {"available": True, "devices": []}
    source = await _ask(request, aid, "mirror_identity", project=pid, passive=True, timeout=5)
    try:
        name, repositories = core.mirror_source_info(source)
    except ValueError:
        raise code._refuse(502, "bridge", BAD_PROJECT) from None
    shared = core.mirror_discovery_shared(state.DB, uid)
    parallel = asyncio.Semaphore(4)

    async def inspect(agent):
        target = agent["id"]
        context = groups, shared, own, mirror_groups.name_key
        if target not in bridge.LINKS or not _can_discover(target):
            status = "offline" if target not in bridge.LINKS else "unsupported"
            return core.mirror_probe(agent, status, None, *context)
        async with parallel:
            try:
                data = await code.open_without_pin(request, agent, lambda: _ask(
                    request, target, "mirror_candidates", name=name, repositories=repositories,
                    passive=True, timeout=25))
            except HTTPException as error:
                return core.mirror_probe(agent, error.detail, None, *context)
        return core.mirror_probe(agent, None, data, *context)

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
    if not core.mirror_pair_ok(mine, other):
        raise _gone()
    destination = other["agent"]
    to, exclude, pair, history, scan, destination_args = core.mirror_pair_requests(
        mine, other, location, bridge.LINKS, automatic, mirror_groups, (_exclude, _reasons, REVISIONS_CAP))
    source, target = await asyncio.gather(
        _listed(request, aid, "mirror_scan", background=background, **scan),
        _listed(request, destination, "mirror_destination", background=background, **destination_args))
    project = _pid(target)
    _private_destination(destination, project)
    link, from_link = bridge.LINKS.get(destination), bridge.LINKS.get(aid)
    if link is None or from_link is None:
        raise code._refuse(409, "offline", "компьютер не на связи")
    platform = link.hello.get("platform")
    source_platform = from_link.hello.get("platform")

    scope = mine["id"], aid, pid, other["id"], to, project
    plan = await asyncio.to_thread(core.mirror_tree_plan, scope, (source, target), pair, (platform, source_platform),
                                   history, (_entries, _portable, mirror_groups.held_from))
    result, raw, entries, current, updates, remove, revisions = plan
    comparison = _Comparison(result, to, raw, entries, current, updates, remove, pair, exclude, other["id"],
                             platform, source_platform, revisions)
    _owner(request, aid, pid, background)
    _check_address(mine)
    _check_address(other)
    if other["project"] != project:
        with _transaction():
            if mirror_groups.get(other["id"]) is not None:
                # Слияние строк одной папки может оставить другую строку: пара после передачи — на неё.
                comparison = comparison._replace(copy=mirror_groups.place(other["id"], project=project))
    return comparison


async def _record(x, y, state_x, state_y, synced, *, first=False, revisions=None, addresses=()):
    """Записать синхронизацию X → Y (`first` — первая сверка совпадающих копий, `mirror_groups.seal`). Блобы чтутся и
    пишутся на цикле событий, разбор и шифрование — в потоке; если за это время другая передача той же копии успела
    записать своё — посчитать заново (последняя попытка — целиком на цикле)."""
    settings = synced, first, revisions
    for attempt in range(4):
        if attempt < 3:
            snap = mirror_groups.snapshot(x, y)
            prepared = snap, await asyncio.to_thread(mirror_groups.compute, snap, state_x, state_y)
        else:
            prepared = None, (state_x, state_y)
        with _transaction():
            saved = core.mirror_record_sync(state.DB, (x, y), prepared, settings, addresses, _check_address,
                                            mirror_groups)
            if saved is not None:
                return


async def _sync(request, mine, other, selected, progress, comparison=None):
    """Передача по плану `selected`; `comparison` — уже готовая сверка (синхронизация после хода)."""
    aid, pid, destination = mine["agent"], mine["project"], other["agent"]
    ticket = secrets.token_hex(16)
    started = False
    reported = None
    try:
        if comparison is None:
            comparison = await _compare(request, mine, other, background=True)
        try:
            transfer = await asyncio.to_thread(core.MirrorTransfer, comparison, selected, _selection, CHUNK)
        except ValueError as exc:
            if str(exc) != "plan":
                raise
            raise code._refuse(409, "conflict", "проект или зеркало изменились — обновите сравнение") from None
        if transfer.begin(progress):
            started = True
            await _ask(request, destination, "mirror_begin", ticket=ticket, background=True, **comparison.to)
            for reads in transfer:
                data = await _ask(request, aid, "mirror_read", project=pid, reads=reads, background=True)
                try:
                    chunks, size = transfer.chunks(reads, data)
                except ValueError:
                    raise code._refuse(502, "bridge", "мост вернул неверный блок файла") from None
                await _ask(request, destination, "mirror_chunk", ticket=ticket, chunks=chunks, background=True)
                progress["bytes"] += size
            latest = await _listed(request, aid, "mirror_scan", project=pid, background=True,
                                   **comparison.exclude, **_reasons(aid))
            options = await asyncio.to_thread(transfer.application, comparison, latest, _entries, _portable)
            if options is None:
                raise code._refuse(409, "conflict", "исходный проект изменился во время передачи — обновите сравнение")
            _private_destination(destination, comparison.result["project"])
            response = await _ask(request, destination, "mirror_apply", ticket=ticket, background=True, **options)
            reported = response.get("revisions")
            started = False
        state_x, state_y, confirmed = await asyncio.to_thread(transfer.states, comparison, reported)
        await _record(mine["id"], comparison.copy, state_x, state_y, clock.NOW(), revisions=confirmed)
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
    agents = core.mirror_preview_destinations(listing["items"], _agent)
    inventories = await _inventories(request, agents)
    _owner(request, aid, pid)
    listing = _listing(aid, pid)
    core.mirror_copy_status(listing["items"], inventories, _copy, _status)
    return listing


def _attach(uid, aid, pid, found, body, project, folder):
    """Решение добавления по свежему чтению (внутри `mirror_groups.transaction()`): H — копия выбранной папки,
    C — текущая копия. (id копии папки, id текущей копии, id снятой прежней копии или None)."""
    result, merged, changed, grp = core.mirror_attach(
        mirror_groups, (uid, aid, pid, found), (body, project, folder), (_at, _named, code._refuse), TRANSFERS,
        (CHANGED, BUSY))
    if merged:
        log.info("зеркало: группа %d слита с %d", changed, grp)
    else:
        log.info("зеркало: копия %d в группе %d", changed, grp)
    return result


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
    project = _pid(target)
    try:
        folder, exists = core.mirror_destination(target, metadata_only)
    except ValueError:
        raise code._refuse(502, "bridge", BAD_DESTINATION) from None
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
    return core.preview_exclusions(entries, prior, proposed, windows)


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
    try:
        exclude, patterns = core.mirror_exclusions(body.exclude, body.patterns, code.PATH_MAX)
    except ValueError as exc:
        if str(exc) == "path":
            raise code._refuse(422, "path", BAD_PATH) from None
        if str(exc) == "git":
            raise code._refuse(422, "invalid", "каталог .git переносится целиком") from None
        raise code._refuse(422, "invalid", "недопустимый шаблон исключения") from None
    if preview:
        if _listing(aid, pid).get("exclude_reenter"):
            raise code._refuse(409, "reenter", REENTER)
        return await _preview_group(request, mine, (exclude, patterns or []))
    agents = (row["agent"] for row in mirror_groups.members(mine["grp"]))
    if not core.mirror_check_policy(agents, TRANSFERS, (exclude, patterns), (EXCLUDE_CAP, PATTERNS_CAP),
                                    code.require_capability):
        raise code._refuse(409, "busy", BUSY)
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
    checkpoint = core.mirror_checkpoint(mine["id"], comparison, mirror_groups.pair)
    if checkpoint == "seal":
        # Первая сверка совпадающих копий фиксирует оба состояния пары.
        addressed = _copy(comparison.copy)
        state_y = await asyncio.to_thread(_next_baseline, comparison.entries, comparison.current, None, {}, [])
        _owner(request, aid, pid)
        await _record(mine["id"], comparison.copy, comparison.raw, state_y, None, first=True,
                      revisions=comparison.revisions, addresses=(mine, addressed))
    elif checkpoint == "revisions":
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
    progress = core.mirror_begin_manual(mine, other, TRANSFERS, RESULTS, (TRANSFERS_MAX, RESULTS_MAX))
    if progress is None:
        raise code._refuse(409, "busy", "уже выполняется передача зеркала — дождитесь окончания")
    TRANSFERS[destination] = asyncio.create_task(_sync(request, mine, other, selected, progress))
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
    rows = mirror_groups.members(mine["grp"])
    pending = core.mirror_after_turn(mine, rows, TRANSFERS, RESULTS, (TRANSFERS_MAX, RESULTS_MAX), live, expired)
    for other, progress in pending:
        TRANSFERS[other["agent"]] = asyncio.get_running_loop().create_task(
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
    source, agent = core.mirror_device_pair(state.DB, mine["agent"], other["agent"])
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
    action = core.mirror_auto_action(mine, mirror_groups.get(mine["id"]), comparison)
    if action in ("done", "reviewed"):
        progress.update(state=action)
        return
    if action == "differs":
        progress.update(state=action)
        log.info("зеркало %d→%d: после хода есть различия", mine["id"], other["id"])
        push.notify_later(request.state.user.id, *core.mirror_reminder(DIFFERS, place, agent, mine, other),
                          kind="service")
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
    return core.mirror_display_address(row, mirror_groups.location, InvalidToken)


def _agent(aid):
    row = state.DB.execute("SELECT id, name, user_id, has_pin FROM agents WHERE id=?", (aid,)).fetchone()
    if row is None:
        raise HTTPException(404, {"code": "not_found", "message": "компьютер не найден"})
    return row


async def _catalog(request, agent):
    aid = agent["id"]
    data = await code.open_without_pin(request, agent, lambda: code.ask(
        request, aid, "projects", refresh=True, quiet=True, passive=True, reply_timeout=10))
    try:
        return core.copy_catalog(data)
    except ValueError:
        raise code._refuse(502, "bridge", BAD_PROJECT) from None


async def _inventories(request, agents):
    parallel = asyncio.Semaphore(4)

    async def one(agent):
        async with parallel:
            try:
                return await _catalog(request, agent)
            except HTTPException as error:
                return core.mirror_inventory_error(error.detail.get("code"))

    return dict(zip((agent["id"] for agent in agents), await asyncio.gather(*(one(agent) for agent in agents))))


def _path_api(aid):
    link = bridge.LINKS.get(aid)
    return ntpath if link is not None and link.hello.get("platform") == "win32" else posixpath


def _choices(row, place, items):
    """Свободные проекты того же компьютера. Совпадение имени — подсказка, адрес выбирает владелец."""
    return core.mirror_available_folders(state.DB, row, place.get("name"), _path_api(row["agent"]), items)


def _status(row, place, inventories):
    return core.mirror_status(row, place, inventories, _path_api(row["agent"]), _choices)


async def _peer_repositories(request, row):
    """Хеши remotes одной доступной копии группы. PIN другого компьютера не запрашивается."""
    peers = core.mirror_peers(mirror_groups.members(row["grp"]), row["agent"])
    for peer in peers:
        aid = peer["agent"]
        if not _can_discover(aid):
            continue
        try:
            data = await code.open_without_pin(request, _agent(aid), lambda: _ask(
                request, aid, "mirror_identity", project=peer["project"], passive=True, timeout=5))
        except HTTPException:
            continue
        repos = data.get("repositories")
        if repos and core.copy_repositories(repos):
            return repos
    return []


@all_router.get("")
async def all_mirrors(request: Request):
    """Все копии компьютеров учётки (компьютер → проект → остальные копии группы): адрес, флажок `auto`,
    «проекта больше нет» (`missing`) по ответу моста, у остальных копий — время синхронизации с этой и ход передачи."""
    uid = request.state.user.id
    inventories = await _inventories(request, core.mirror_catalog_agents(state.DB, uid))
    if not code._session_open(request.state.digest):
        raise code._refuse(409, "closed", "Сеанс Студии закрыт")
    return core.mirror_account_map(state.DB, uid, inventories, _place_of, _status, bridge.LINKS, RESULTS)


@all_router.get("/{cid}/folder")
async def copy_folders(cid: int, request: Request):
    row = _own_copy(request, cid)
    aid = row["agent"]
    code.require_capability(aid, GROUPS_CAP)
    inventory, complete = await _catalog(request, _agent(aid))
    place = _place_of(row)
    items = _choices(row, place, inventory)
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
                core.copy_matches(items, data.get("items"))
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
    _pid(target)
    try:
        folder = core.mirror_destination_valid(target, body.project, found["folder"], metadata_only)
    except ValueError as exc:
        if str(exc) == "changed":
            raise code._refuse(409, "conflict", CHANGED) from None
        raise code._refuse(404, "not_found", "найденная папка больше недоступна — обновите поиск") from None
    _own_copy(request, cid)
    with _transaction():
        _check_address(row)
        if _copy_busy(row):
            raise code._refuse(409, "busy", BUSY)
        _private_destination(aid, body.project)
        if not core.mirror_reassign(state.DB, row, body.project, found, mirror_groups.name_key, mirror_groups.place):
            raise code._refuse(409, "exists", "эта папка уже назначена зеркалом")
    core.mirror_forget_results(state.DB, RESULTS, cid)
    log.info("зеркало: изменён адрес копии %d", cid)
    return {"id": cid, "project": body.project, "name": found["name"], "folder": folder}


@all_router.put("/{cid}/auto")
async def set_auto(cid: int, request: Request):
    """«Синхронизировать после хода» копии: после успешного хода в её проекте — в остальные копии группы."""
    body = await _body(request, Auto)
    row = _own_copy(request, cid)
    try:
        return core.mirror_transfer_config(state.DB, RESULTS, row["id"], body.auto, body.review)
    except ValueError as exc:
        if str(exc) == "busy":
            raise code._refuse(409, "busy", BUSY) from None
        raise code._refuse(422, "mirror", "выберите отправку или сверку после хода") from None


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
