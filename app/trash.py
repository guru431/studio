"""Корзина (шаг схемы 58): удалённая запись истории сначала получает `deleted` — время переноса — и уходит из
лент и поиска (триггеры `search_<таблица>_hide` и фильтр `search.TRASHED`); окончательно её удаляет уборка через
TRASH_SEC или владелец.

- Таблицы с корзиной — `TABLES` (тот же набор, что `db._TRASH_58` шага 58). Вид записи корзины — `KINDS`
  (ключ — таблица): раздел, окончательное удаление `purge(user_id, id)` раздела, название строки, её файлы.
  Новый раздел — строка в `KINDS`. Чат озвучки, удалённый целиком, — одна запись (`Kind.group`: строки с тем же
  `chat_id` и той же отметкой `deleted`). Отдельный образец голоса (шаг схемы 61) — вид `voice_samples`: его таблица —
  вид базы `voice_sample_items` (отметка — в `voice_sample_trash`), «Вернуть» — UPDATE вида; у голоса больше
  `voices.SAMPLES_MAX` живых — отказ (`Kind.restoring`).
- `GET /api/trash` → `[{kind, section, id, title, deleted, bytes}]` своих (новые сверху; разделы, закрытые
  блокировкой, — мимо); `POST /api/trash/{kind}/{id}/restore` — вернуть (строки поиска — `search.reindex_item`);
  `DELETE /api/trash/{kind}/{id} {password}` — окончательно одну (группу — всю, по id любой её строки). Чужая запись и запись не в корзине — 404: администратор
  чужую корзину не видит и не возвращает. «Вернуть» и «Удалить навсегда» закрыты, пока заперт любой раздел
  (`lock_policy.blocks`).
- `POST /api/trash/empty {password}` — окончательно всё своё; пароль — `auth.confirm_password` (те же проверка и
  паузы, что у выключения блокировки), как у `DELETE /api/history` (account_profile.py).
- «Хранилище» (`GET /api/me/storage`, account_profile.py): `storage` — самые тяжёлые живые записи (HEAVIEST, по сумме
  `media.size` их файлов), корзина и неудачные по разделам; `move_failed` — неудачные и отменённые без содержимого
  пользователя (FAILED) в корзину.
- Уборка `start_purger`: раз в PURGE_EVERY_SEC (отметка — `settings` PURGE_KEY, переживает перезапуски, как
  `media.orphans_due`) — `purge` записей старше TRASH_SEC.
- Прежний код (до шага 58) столбец `deleted` не читает и показывает записи корзины как обычные: перед откатом
  `ROLLBACK_58` проверяет, что нет живых диалогов с защищёнными данными, выключает защищённые серверы MCP
  и окончательно удаляет корзину (с каскадами). Файлы потом убирает чистка сирот прежнего кода.
- Журнал — вид, начало id и числа; названий и имён файлов нет.
"""
import asyncio
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

import auth
import chat_projects
import clock
import images
import lock_policy
import operations
import screenlock
import search
import state
import translate
import videos
from studio_native import core, execute

TABLES = core.RECYCLE_TABLES
ROLLBACK_MCP_KEY = core.RECYCLE_ROLLBACK_KEY
ROLLBACK_58 = core.RECYCLE_ROLLBACK

#: перед откатом на код до шага 61 (тот образцы корзины видит и озвучивает ими): окончательно удалить образцы из
#: корзины — отметки уходят каскадом, файлы потом убирает чистка сирот прежнего кода
ROLLBACK_61 = "DELETE FROM voice_samples WHERE id IN (SELECT id FROM voice_sample_trash);\n"

TRASH_SEC = 14 * 86400
PURGE_EVERY_SEC = 86400
CHECK_SEC = 3600                 # как часто уборка смотрит на отметку
PURGE_KEY = "trash"              # settings: {at, purged} последнего прохода уборки
GONE = {"code": "gone", "message": "такой записи в корзине нет"}

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/trash")


def forward() -> None:
    """Вернуть включённые до отката защищённые MCP при запуске версии с их защитой."""
    row = core.service_setting(state.DB, ROLLBACK_MCP_KEY)
    if row is None:
        return
    with state.transaction(nested=False):
        changed = core.recycle_reactivate(state.DB, ROLLBACK_MCP_KEY, row["value"])
    log.info("корзина: после отката возвращено защищённых MCP %d", changed)


@dataclass(frozen=True)
class Kind:
    table: str
    section: str                                  # раздел страницы (`sections-meta.js`) и блокировки
    purge: Callable[[int, str], Awaitable[None]]  # окончательное удаление раздела; записи нет — ничего
    title: Callable[[object], str | None] | None  # готовое название или None для сокращения текста из column
    files: str                                    # SQL: id файлов записи (`:id`), для `bytes`
    search: "str | None" = None                   # раздел поиска (`search.TITLES`), если запись в индексе
    live: str = ""                                # условие строки, которую видно и можно вернуть
    group: str = ""                               # столбец группы: строки с тем же значением и той же отметкой
                                                  # `deleted` (удалены одним действием) — одна запись корзины
    column: str = "name"                          # столбец названия: списки корзины и «Хранилища»
                                                  # не читают полных текстов записей на цикле событий
    fallback: str = ""
    restoring: "Callable[[int, list[str]], None] | None" = None   # перед «Вернуть» строк (`uid`, id): отказ —
                                                  # HTTPException, или вернуть заодно части записи
    part: str = ""                                # условие строки (SQL по таблице без псевдонима), что ушла в
                                                  # корзину частью записи другого вида (скан перевода): её нет в
                                                  # списке, её не возвращают и не удаляют саму, уборка и очистка
                                                  # корзины её пропускают — удаляет `purge` той записи
                                                  # (`recycle_exclusions`)


HEAD = 80                                         # знаков текста записи в названии строки корзины
KINDS: dict[str, Kind] = core.recycle_catalog(Kind)


def _kind(name: str) -> Kind:
    return core.recycle_kind(KINDS, name, HTTPException, GONE)


def _members(kind: Kind, uid: int, item_id: str, live: str = "") -> list[str]:
    """id строк записи корзины `item_id`: она сама, а у вида с `group` — все строки её группы (тот же столбец группы
    и та же отметка `deleted`). Чужая, не в корзине или часть записи другого вида (`Kind.part`) — []."""
    return core.recycle_members(state.DB, kind, uid, item_id, live)


@router.get("")
async def list_trash(request: Request, details: bool = False):
    """Группа (`Kind.group`) — одна строка: id и название первой записи, объём — всех."""
    hidden = lock_policy.hidden(request.state.digest)
    return core.recycle_page(state.DB, request.state.user.id, hidden, KINDS, HEAD, details, TRASH_SEC)


@router.post("/{kind}/{item_id}/restore", status_code=204)
async def restore(kind: str, item_id: str, request: Request):
    uid, found = request.state.user.id, _kind(kind)
    count = core.recycle_restore_item(state.DB, uid, kind, found, item_id,
                                      (operations.check, _members, chat_projects.access, search.reindex_item),
                                      (HTTPException, GONE))
    log.info("корзина: %s %s возвращено, строк %d", kind, item_id[:8], count)
    return Response(status_code=204)


class Confirm(BaseModel):
    """Пароль учётки для окончательного удаления."""
    password: str = Field("", max_length=screenlock.PASSWORD_MAX)


@router.delete("/{kind}/{item_id}", status_code=204)
async def delete_forever(kind: str, item_id: str, request: Request, body: Confirm | None = None):
    uid, found = request.state.user.id, _kind(kind)
    confirmed = core.recycle_confirmed_group(found, uid, item_id, _members, HTTPException, GONE)
    await auth.confirm_password(uid, body.password if body else "", "удаление записи корзины",
                                digest=request.state.digest)
    ids = core.recycle_after_confirmation(found, uid, item_id, confirmed, operations.check, _members)
    await execute(core.recycle_delete_group(state.DB, found, kind, uid, ids))
    log.info("корзина: %s %s удалено навсегда, строк %d", kind, item_id[:8], len(ids))
    return Response(status_code=204)


@router.post("/empty")
async def empty(body: Confirm, request: Request):
    """Окончательно всё своё из корзины. Запись, которая сейчас не удаляется (скан перевода ещё останавливается —
    409), остаётся в корзине: `left`."""
    uid = request.state.user.id
    await auth.confirm_password(uid, body.password, "очистка корзины", digest=request.state.digest)
    auth.recheck(request)
    operations.check(uid)
    result = await execute(core.recycle_empty(state.DB, KINDS, uid, operations.check, HTTPException))
    log.info("пользователь %d: корзина очищена — %d, осталось %d", uid, result["purged"], result.get("left", 0))
    return result


# ---- «Хранилище» ----------------------------------------------------------------

HEAVIEST = 50
#: неудачные и отменённые записи по таблицам — только без содержимого пользователя: «Хранилище» переносит их в
#: корзину разом. Остаются: озвучка с прежним звуком после сбоя повтора, расшифровка с единственной ссылкой на
#: запись (другая живая попытка той же записи — не неудачная), скан с распознанными страницами, перевод с
#: переведёнными кусками. Условие — SQL по строке таблицы без псевдонима (его берут и SELECT, и UPDATE)
FAILED = core.RECYCLE_FAILED
FAILED_SECTIONS = {KINDS[table].section: table for table in FAILED}


def storage(user_id: int, hidden: "set[str] | frozenset[str]") -> dict:
    """`heaviest` — без разделов, закрытых блокировкой (названия — содержимое); медиа диалога — в весе диалога."""
    return core.recycle_usage(state.DB, user_id, hidden, KINDS, FAILED, (images.MCP_PHOTOS, videos.MCP_VIDEOS),
                              (HEAD, HEAVIEST))


def move_failed(user_id: int, sections: list[str]) -> int:
    """Неудачные и отменённые записи разделов без содержимого (FAILED) — в корзину (кончившиеся: идущих среди них
    нет). Итог — сколько."""
    moved = core.recycle_move_failed(state.DB, user_id, sections, FAILED_SECTIONS, FAILED, clock.NOW())
    log.info("пользователь %d: неудачные в корзину — %d", user_id, moved)
    return moved


# ---- уборка ---------------------------------------------------------------------

def last_purge() -> "dict | None":
    return core.cleanup_report(state.DB, PURGE_KEY)


def purge_due_now() -> bool:
    return core.cleanup_due(last_purge(), clock.NOW, PURGE_EVERY_SEC)


async def purge_expired() -> int:
    """Записи корзины старше TRASH_SEC — окончательно (`Kind.purge`); перед каждой — проверка заново: её могли
    вернуть, пока шла предыдущая. Сбой одной записи не останавливает прочие. Итог — число удалённых."""
    edge = clock.NOW() - TRASH_SEC
    done = await execute(core.recycle_expire(state.DB, KINDS, edge, translate, log))
    import chat_project_files
    done = core.recycle_complete(state.DB, edge, done, chat_project_files.purge_expired, clock.NOW, PURGE_KEY)
    if done:
        log.info("корзина: удалено по сроку — %d", done)
    return done


async def _purge_loop() -> None:
    while True:
        try:
            if purge_due_now():
                await purge_expired()
        except Exception as e:                       # noqa: BLE001
            log.warning("корзина: сбой уборки (%s)", type(e).__name__)
        await clock.SLEEP(CHECK_SEC)


def start_purger() -> asyncio.Task:
    """Первый взгляд на отметку — сразу при старте службы."""
    return asyncio.create_task(_purge_loop())
