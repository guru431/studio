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
from typing import Annotated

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
from studio_native import core, execute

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
    _checks.guard(request, aid, pid, background, project_access.owner, code)


def _copy(cid):
    """Копия с именем её компьютера."""
    return core.mirror_get_copy(state.DB, cid, True)


def _at(agent, root, name, project=None):
    """Копия папки `root`/`name` (или проекта `project`) компьютера `agent`."""
    return core.mirror_find_copy(state.DB, agent, project, (root, mirror_groups.name_key(name)))


def _check_address(row):
    _checks.verify(state.DB, row)


def _named(row):
    """`{"name": имя папки копии}` для отказа — какому проекту она назначена (только имя, без пути машины; в журнал
    не идёт). Адрес неизвестен или не расшифровать — пусто."""
    return core.mirror_display_name(row, mirror_groups.location, InvalidToken)


def _item(mine, row):
    """Другая копия группы с точки зрения текущей `mine`. Адрес не расшифровать (сменился `STUDIO_DATA_KEY`) — без
    имени и папки, с `reenter`: список грузится, и копию можно отвязать; адрес ещё неизвестен (копия-источник
    прежнего зеркала) — `unknown`."""
    return core.mirror_peer(row, row["agent"] in bridge.LINKS, _place_of(row),
                            mirror_groups.synced(mine["id"], row["id"]), RESULTS.get((mine["id"], row["id"])))


def _listing(aid, pid):
    """Список без обращений к мостам (его берёт и цифра на кнопке). `pending` — у компьютера есть копии без `pid`
    или адреса, а текущая не найдена или без адреса: `locate` может их дописать."""
    return core.mirror_project_list(state.DB, aid, pid, bridge.LINKS, RESULTS,
                                    (_place_of, mirror_groups.exclusion_policy, InvalidToken))


def _gone():
    """Копии (или группы) с этим id больше нет — отвязана или слита с другой строкой той же папки. Окно узнаёт
    отказ по признаку `gone`, а не по словам (их переводит страница), и перечитывает список."""
    return code._refuse(404, "not_found", NOT_FOUND, gone=True)


_checks = core.WorkspaceMirrors(code._refuse, _gone, InvalidToken, HTTPException,
                                (CHANGED, BUSY, BAD_PROJECT, BAD_DESTINATION, REENTER))


def _pair(request, aid, pid, cid):
    """(текущая копия, другая копия `cid` той же группы); иначе 404."""
    _owner(request, aid, pid)
    return _checks.pair(state.DB, request, aid, pid, cid, project_access.owner)


def _where(row):
    """`{name, folder}` копии для просьб мосту; сменился ключ — 409 `reenter`."""
    return _checks.location(row, mirror_groups.location)


def _exclude(grp, agents):
    return core.mirror_check_exclusions(grp, agents, mirror_groups.exclusion_policy, EXCLUDE_MAX,
                                        (EXCLUDE_CAP, PATTERNS_CAP), code.require_capability,
                                        (code._refuse, _gone, InvalidToken, REENTER))


def _groups(aid):
    return core.workspace_mirror_support(bridge.LINKS.get(aid), GROUPS_CAP, False)


def _reasons(aid):
    """Причины пропуска просим только у мостов с `hello.mirror_groups`: прежний мост поля не знает."""
    return {"reasons": True} if _groups(aid) else {}


_pid = _checks.project


async def _ask(request, aid, op, *, timeout=180, background=False, **args):
    # В обоих направлениях доступ должен оставаться доступом владельца, включая каждый блок данных.
    # `background` — передача (`_sync`): её разрешение проверено при запуске незапертой сессией, блокировка экрана
    # по таймеру её не обрывает; выход, гашение сессии, отключение учётки и отзыв компьютера — обрывают.
    _checks.guard(request, aid, None, background, project_access.owner, code)
    return await code.ask(request, aid, op, quiet=True, reply_timeout=timeout, while_locked=background, **args)


async def _listed(request, aid, op, **args):
    """Список файлов копии (`mirror_scan`, `mirror_destination`). Мост без `hello.mirror_groups` при открытой базе
    SQLite отказывает во всём списке (`OLD_SQLITE`) — окно просит обновить мост этого компьютера: новый мост такую
    базу пропускает."""
    try:
        return await _ask(request, aid, op, **args)
    except HTTPException as error:
        raise _checks.listing_failure(state.DB, aid, error, OLD_SQLITE, _groups) from None


def _entries(data, *, missing=False, reasons=None, revisions=None):
    """Список файлов моста. Любой пропуск (`kind == "skip"`, причина — короткая строка) становится обычным `SKIP`:
    будущий мост с новой причиной не ломает сравнение; известная причина из `SKIP_REASONS` — в `reasons[путь]`."""
    return core.mirror_scan_result(data, missing, (reasons, revisions), (MAX_ENTRIES, code.PATH_MAX, SKIP_REASONS),
                                   DIR, EXTERNAL_GIT, code._refuse)


def _plan(source, destination, baseline, *, windows=False, held=None, revised=()):
    """`held` — `{путь: {(вид, значение, размер, режим)}}`: что источник уже держал на момент своих синхронизаций
    (`mirror_groups.held`). Запись копии из этого набора — не локальное изменение (правило 3)."""
    return core.mirror_plan(source, destination or {}, baseline or {}, windows, held or {}, revised)


_portable = _checks.portable


def _selection(plan, selected, updates, remove):
    return core.mirror_selected_changes(plan, selected, updates, remove, code._refuse)


def _source_state(raw, previous, pending):
    """Состояние источника пары: его манифест до приведения к платформе, а для путей, не применённых в копии
    (`pending`), — прежняя запись пары, если она есть."""
    return core.source_state(raw, previous or {}, pending)


def _next_baseline(source, current, previous, updates, remove):
    return core.next_baseline(source, current or {}, previous or {}, updates, remove)


def _private_destination(aid, project):
    if not core.mirror_private(state.DB, aid, project):
        raise code._refuse(409, "conflict", "папка назначения открыта другим пользователям Студии")


def _can_discover(aid):
    return core.workspace_mirror_support(bridge.LINKS.get(aid), DISCOVERY_CAP, True)


async def _address(request, other, background=False):
    """(копия, её `{name, folder}`) для записи; у копии-источника прежнего зеркала адреса ещё нет — спросить её мост."""
    return await execute(core.mirror_resolve_address(request, other, background))


@router.post("/discover")
async def discover(aid: int, pid: str, request: Request, destination: int | None = None):
    return await execute(core.mirror_discover_devices(request, aid, pid, destination))


async def _compare(request, mine, other, background=False, *, automatic=False):
    """Сверка пары «текущая копия `mine` → другая копия `other`»."""
    return await execute(core.mirror_compare_pair(request, mine, other, background, automatic))


async def _record(x, y, state_x, state_y, synced, *, first=False, revisions=None, addresses=()):
    """Записать синхронизацию X → Y (`first` — первая сверка совпадающих копий, `mirror_groups.seal`). Блобы чтутся и
    пишутся на цикле событий, разбор и шифрование — в потоке; если за это время другая передача той же копии успела
    записать своё — посчитать заново (последняя попытка — целиком на цикле)."""
    await execute(core.mirror_record_pair(state.DB, (x, y), (state_x, state_y),
                                          (synced, first, revisions), addresses, _checks))


async def _sync(request, mine, other, selected, progress, comparison=None):
    """Передача по плану `selected`; `comparison` — уже готовая сверка (синхронизация после хода)."""
    def failed(error):
        if not isinstance(error, (HTTPException, InvalidToken, ValueError, OSError, sqlite3.Error)):
            raise error
        _checks.failed(progress, (mine, other), error, False, log)

    try:
        await execute(core.mirror_transfer_run(request, (mine, other), selected, progress,
                                               secrets.token_hex(16), comparison, failed))
    except (HTTPException, InvalidToken, ValueError, OSError, sqlite3.Error) as error:
        failed(error)
    finally:
        _release(other["agent"])


@router.get("")
async def list_mirrors(aid: int, pid: str, request: Request):
    _owner(request, aid, pid)
    return _listing(aid, pid)


@router.post("/locate")
async def locate(aid: int, pid: str, request: Request):
    """Уточнить адреса прежних копий и проверить папки других компьютеров при открытии окна."""
    return await execute(core.mirror_locate_copies(request, aid, pid))


@router.post("", status_code=201)
async def create(aid: int, pid: str, request: Request):
    return await execute(core.mirror_create_copy(request, aid, pid))


_preview_exclusions = core.preview_exclusions


async def _preview_group(request, mine, proposed):
    return await execute(core.mirror_preview(request, mine, proposed))


@router.put("/exclude")
async def set_exclude(aid: int, pid: str, request: Request, preview: bool = False):
    """Общие пути и шаблоны исключений группы. Мост сохраняет исключённое в обеих копиях и переносит `.git` целиком."""
    return await execute(core.mirror_edit_exclusions(request, aid, pid, preview))


@router.get("/{cid}")
async def get(aid: int, pid: str, cid: int, request: Request):
    mine, other = _pair(request, aid, pid, cid)
    return _item(mine, _copy(other["id"]))


@router.post("/{cid}/compare")
async def compare(aid: int, pid: str, cid: int, request: Request):
    return await execute(core.mirror_compare_copies(request, aid, pid, cid))


@router.post("/{cid}/diff")
async def file_diff(aid: int, pid: str, cid: int, request: Request):
    return await execute(core.mirror_file_diff(request, aid, pid, cid))


@router.post("/{cid}/sync", status_code=202)
async def sync(aid: int, pid: str, cid: int, request: Request):
    return await execute(core.mirror_start_transfer(request, aid, pid, cid))


@router.delete("/{cid}", status_code=204)
async def unlink(aid: int, pid: str, cid: int, request: Request):
    """Только настройка: папка копии остаётся. Осталась одна копия — группа удаляется с ней и с исключениями."""
    _, other = _pair(request, aid, pid, cid)
    _checks.remove_copy(state.DB, other, False)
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
    core.mirror_schedule(state.DB, request, (aid, pid, place), (TRANSFERS, RESULTS),
                         (TRANSFERS_MAX, RESULTS_MAX, expired), (project_access.owner, HTTPException, code._session_open),
                         (Request, asyncio.get_running_loop, _auto))


def _release(destination):
    if TRANSFERS.get(destination) is asyncio.current_task():
        del TRANSFERS[destination]


async def _auto(request, mine, other, progress, place):
    await execute(core.mirror_run_automatic(request, mine, other, progress, place))


# ---- все зеркала учётки («Настройки» → «Агенты») ---------------------------------------

def _own_copy(request, cid):
    """Копия своего компьютера; чужая или исчезнувшая — 404 `gone`."""
    return _checks.owned(state.DB, request, cid, project_access.owner)


def _place_of(row):
    """`{name, folder}` копии для списка; нечитаемо — `reenter`, ещё неизвестно — `unknown`."""
    return core.mirror_display_address(row, mirror_groups.location, InvalidToken)


def _agent(aid):
    return _checks.agent(state.DB, aid)


async def _catalog(request, agent):
    aid = agent["id"]
    data = await code.open_without_pin(request, agent, lambda: code.ask(
        request, aid, "projects", refresh=True, quiet=True, passive=True, reply_timeout=10))
    return _checks.catalog(data)


async def _inventories(request, agents):
    return await execute(core.mirror_inventory(request, agents))


def _path_api(aid):
    link = bridge.LINKS.get(aid)
    return ntpath if link is not None and link.hello.get("platform") == "win32" else posixpath


def _choices(row, place, items):
    """Свободные проекты того же компьютера. Совпадение имени — подсказка, адрес выбирает владелец."""
    return core.mirror_available_folders(state.DB, row, place.get("name"), _path_api(row["agent"]), items)


def _status(row, place, inventories):
    return core.mirror_status(row, place, inventories, _path_api(row["agent"]), _choices)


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
    return await execute(core.mirror_folder_choices(request, cid))


@all_router.put("/{cid}/folder")
async def set_copy_folder(cid: int, request: Request):
    return await execute(core.mirror_set_folder(request, cid))


@all_router.put("/{cid}/auto")
async def set_auto(cid: int, request: Request):
    """«Синхронизировать после хода» копии: после успешного хода в её проекте — в остальные копии группы."""
    body = await _body(request, Auto)
    row = _own_copy(request, cid)
    return _checks.configure(state.DB, RESULTS, row, body)


@all_router.delete("/{cid}", status_code=204)
async def unlink_copy(cid: int, request: Request):
    """Отвязать копию из общего списка — и копию проекта, которого больше нет (переименован или удалён): только
    настройка, папка остаётся. Идёт передача с её участием — 409 `busy`."""
    row = _own_copy(request, cid)
    _checks.remove_copy(state.DB, row, True)
    return Response(status_code=204)


async def stop():
    await execute(core.service_cancel(TRANSFERS.values()))
    TRANSFERS.clear()
    RESULTS.clear()
