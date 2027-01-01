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
    return await execute(core.mirror_settings_body(request, model, limit))


_owner = core.mirror_require_owner

#: Копия с именем её компьютера.
_copy = core.mirror_agent_copy

#: Копия папки `root`/`name` (или проекта `project`) компьютера `agent`.
_at = core.mirror_at_location


def _check_address(row):
    _checks.verify(state.DB, row)


#: `{"name": имя папки копии}` для отказа — какому проекту она назначена (только имя, без пути машины; в журнал
#: не идёт). Адрес неизвестен или не расшифровать — пусто.
_named = core.mirror_named_copy

#: Другая копия группы с точки зрения текущей `mine`. Адрес не расшифровать (сменился `STUDIO_DATA_KEY`) — без
#: имени и папки, с `reenter`: список грузится, и копию можно отвязать; адрес ещё неизвестен (копия-источник
#: прежнего зеркала) — `unknown`.
_item = core.mirror_item_view

#: Список без обращений к мостам (его берёт и цифра на кнопке). `pending` — у компьютера есть копии без `pid`
#: или адреса, а текущая не найдена или без адреса: `locate` может их дописать.
_listing = core.mirror_current_listing


def _gone():
    """Копии (или группы) с этим id больше нет — отвязана или слита с другой строкой той же папки. Окно узнаёт
    отказ по признаку `gone`, а не по словам (их переводит страница), и перечитывает список."""
    return code._refuse(404, "not_found", NOT_FOUND, gone=True)


_checks = core.WorkspaceMirrors(code._refuse, _gone, InvalidToken, HTTPException,
                                (CHANGED, BUSY, BAD_PROJECT, BAD_DESTINATION, REENTER))


#: (текущая копия, другая копия `cid` той же группы); иначе 404.
_pair = core.mirror_current_pair


def _where(row):
    """`{name, folder}` копии для просьб мосту; сменился ключ — 409 `reenter`."""
    return _checks.location(row, mirror_groups.location)


def _exclude(grp, agents):
    return core.mirror_check_exclusions(grp, agents, mirror_groups.exclusion_policy, EXCLUDE_MAX,
                                        (EXCLUDE_CAP, PATTERNS_CAP), code.require_capability,
                                        (code._refuse, _gone, InvalidToken, REENTER))


_groups = core.mirror_groups_available

#: Причины пропуска просим только у мостов с `hello.mirror_groups`: прежний мост поля не знает.
_reasons = core.mirror_reason_options


_pid = _checks.project


async def _ask(request, aid, op, *, timeout=180, background=False, **args):
    return await execute(core.mirror_guarded_call(request, aid, op, timeout, background, args))


async def _listed(request, aid, op, **args):
    """Список файлов копии (`mirror_scan`, `mirror_destination`). Мост без `hello.mirror_groups` при открытой базе
    SQLite отказывает во всём списке (`OLD_SQLITE`) — окно просит обновить мост этого компьютера: новый мост такую
    базу пропускает."""
    return await execute(core.mirror_read_list(request, aid, op, args))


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


_private_destination = core.mirror_require_private
_can_discover = core.mirror_discovery_available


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
    await execute(core.mirror_sync_copies(request, mine, other, selected, progress, comparison))


@router.get("")
async def list_mirrors(aid: int, pid: str, request: Request):
    return core.mirror_owner_listing(request, aid, pid)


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
    return core.mirror_owner_item(request, aid, pid, cid)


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
    core.mirror_unlink_request(request, cid, (aid, pid))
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


_release = core.mirror_release_slot


async def _auto(request, mine, other, progress, place):
    await execute(core.mirror_run_automatic(request, mine, other, progress, place))


# ---- все зеркала учётки («Настройки» → «Агенты») ---------------------------------------

def _own_copy(request, cid):
    """Копия своего компьютера; чужая или исчезнувшая — 404 `gone`."""
    return _checks.owned(state.DB, request, cid, project_access.owner)


#: `{name, folder}` копии для списка; нечитаемо — `reenter`, ещё неизвестно — `unknown`.
_place_of = core.mirror_copy_address


def _agent(aid):
    return _checks.agent(state.DB, aid)


async def _catalog(request, agent):
    return await execute(core.mirror_query_catalog(request, agent))


async def _inventories(request, agents):
    return await execute(core.mirror_inventory(request, agents))


_path_api = core.mirror_path_api

#: Свободные проекты того же компьютера. Совпадение имени — подсказка, адрес выбирает владелец.
_choices = core.mirror_current_folders
_status = core.mirror_current_status


@all_router.get("")
async def all_mirrors(request: Request):
    """Все копии компьютеров учётки (компьютер → проект → остальные копии группы): адрес, флажок `auto`,
    «проекта больше нет» (`missing`) по ответу моста, у остальных копий — время синхронизации с этой и ход передачи."""
    return await execute(core.mirror_account_request(request))


@all_router.get("/{cid}/folder")
async def copy_folders(cid: int, request: Request):
    return await execute(core.mirror_folder_choices(request, cid))


@all_router.put("/{cid}/folder")
async def set_copy_folder(cid: int, request: Request):
    return await execute(core.mirror_set_folder(request, cid))


@all_router.put("/{cid}/auto")
async def set_auto(cid: int, request: Request):
    """«Синхронизировать после хода» копии: после успешного хода в её проекте — в остальные копии группы."""
    return await execute(core.mirror_auto_request(request, cid))


@all_router.delete("/{cid}", status_code=204)
async def unlink_copy(cid: int, request: Request):
    """Отвязать копию из общего списка — и копию проекта, которого больше нет (переименован или удалён): только
    настройка, папка остаётся. Идёт передача с её участием — 409 `busy`."""
    core.mirror_unlink_request(request, cid, None)
    return Response(status_code=204)


async def stop():
    await execute(core.mirror_stop_all())
