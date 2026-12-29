"""«В работе» (спека 2026-10-21-studio-jobs-panel): свои задания всех разделов одним списком.

`GET /api/jobs?since=<время>` → `{now, running, finished, push}` (`push` — подписка этой сессии). Идущие — картинки `working`,
`cancelling` и `queued` (серия), описания и переводы промпта «Фото» (только память `images.JOBS`), ролики `queued`/`in_progress`, расшифровки и озвучки `working`/`queued`,
распознавания (кроме сканов перевода и уже отправленного хода чата — `ocr.SERVED`) и переводы
`queued`/`working`/`cancelling`,
ответы чата через сервер (`streaming`, `via='server'`); готовые — закончившиеся не раньше `since` и
начала окна `window_start`: час по умолчанию, `seen` расширяет окно до последнего просмотра (до суток).
Строк не больше FINISHED_MAX; ответ чата через сервер — из памяти `chat.ANSWERED` (ответ с
рассуждением или в очереди за картой бывает долгим — как задание раздела).
`since` — `now` прошлого ответа: часы устройства не участвуют; граница включена — задание, кончившееся
в тот же миг, не теряется, повтор страница отсекает по id. У идущих — `cancel`: адрес отмены своего раздела
(чат — остановка ответа), им пользуется «Отменить» панели; блокировка раздела закрывает его, как любой запрос.
Идущее, что ждёт карту шлюза, несёт `card` (card.py): вид задания на карте, примерно минут, сколько ждущих раньше —
чужие задания только видом и числами.

Только база (строки своего `user_id`, индексы `*_user_created` и `messages_streaming`) и память
модулей (`detail` идущих — те же слова, что у раздела). Ни одного запроса к шлюзу. Журнал — ничего:
названия записей, имена файлов и тексты не пишутся.
"""
import asyncio

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

import auth

import bridge
import card
import chat
import chat_pending
import project_access
import protected_policy
import clock
import lock_policy
import images
import media_spool
import mcp_sections
import ocr
import owui_link
import push
import speeches
import state
import transcripts
import translate
import videos
from studio_native import core

router = APIRouter(prefix="/api/jobs")

JOBS_RECENT_SEC = 3600
JOBS_VISIT_MAX_SEC = chat.ANSWERED_SEC
FINISHED_MAX = 50
SPEECH_TITLE = 40
#: подписи моделей картинок — копия общей таблицы страницы (static/js/models.js), сверяет tests/test_docs.py
MODEL_NAMES = {"lustify": "Lustify", "flux": "FLUX", "snofs": "SNOFS Krea 2", "big-love": "Big Love Eryn1",
               "fineview": "FineView QW21", "muse": "Muse 3.5 Krea 2", "jib-moss": "Jib Mix Moss V2",
               "fineporn": "FinePorn v5", "moody-krea": "Moody Krea v8"}
#: строки описания и перевода промпта «Фото» (`images.TEXT_KINDS`)
TEXT_TITLES = {"description": "Описание фото", "translation": "Перевод промпта"}
STATES = {"done": "done", "error": "error", "failed": "error", "cancelled": "cancelled"}
TERMINAL = tuple(STATES)
HISTORY_TABLES = {"photo": "images", "video": "videos", "transcribe": "transcripts",
                  "translate": "translations", "ocr": "scans", "speech": "speeches"}
RUNNING = {"images": ("working", "cancelling", "queued"), "videos": ("queued", "in_progress"),
           "transcripts": ("working", "queued", "cancelling"), "scans": ocr.RUNNING,
           "translations": translate.RUNNING, "speeches": ("working", "queued", "cancelling")}


def _workbench_jobs(uid=None):
    root = media_spool.root()
    if root is None or not root.is_dir():
        return
    for folder in media_spool.jobs(root):
        if entry := core.board_workbench_job(folder, uid, media_spool.read, media_spool.status):
            yield entry


def active_users(now: float) -> set[int]:
    """Only account IDs, with the same state predicates as the job list. No bridge or upstream calls."""
    return core.board_accounts(
        state.DB, RUNNING, mcp_sections.GALLERY_ACTIVE, now - chat.ALIVE_SEC,
        (images.JOBS.values(), images.TEXT_KINDS, owui_link.LINKS.values(), bridge.INITIATORS, bridge.LINKS),
        _workbench_jobs(), media_spool.ACTIVE,
    )


#: «Отменить» идущей и ждущей строки — обычный адрес отмены раздела (защита раздела — та же: 423)
CANCEL = {"photo": "/api/images/{}/cancel", "video": "/api/videos/{}/cancel", "transcribe": "/api/transcripts/{}/cancel",
          "ocr": "/api/ocr/{}/cancel", "translate": "/api/translate/{}/cancel", "speech": "/api/speeches/{}/cancel"}


def _item(section: str, row, detail: str, speech: str = "") -> dict:
    item = core.history_job(section, row, detail, STATES, CANCEL[section], MODEL_NAMES, speech)
    return card.mark(item, section, row)


def _card(item: dict, section: str, job_id: str) -> None:
    """Задание ждёт карту — `card` (card.info: вид держащего, примерно минут, сколько ждущих раньше)."""
    if (queue := card.info(section, job_id)) is not None:
        item["card"] = queue


def _chat(uid: int) -> list:
    """Идущие ответы через сервер своих диалогов (частичный индекс `messages_streaming`)."""
    rows = core.board_active_chats(state.DB, uid)
    return core.chat_panels(rows, chat.STREAMS, None, _card)


def _workbench_items(uid, after, ident="", queues=None):
    return core.board_media(_workbench_jobs(uid), after, TERMINAL, STATES, media_spool.TTL, ident, queues)


class HistoryQuery(BaseModel):
    id: str = Field("", max_length=128)
    page: int = Field(1, ge=1, le=10000)


async def history(uid, hidden, limit, offset=0, ident="", queues=None):
    """Read only task metadata. Finished rows are not restricted to the notification window."""
    by_section = core.board_queues(state.DB, uid, hidden, ident, HISTORY_TABLES, queues, offset + limit)
    media_items = []
    if "media" not in hidden:
        media_items = await asyncio.to_thread(_workbench_items, uid, 0, ident, queues)
    return core.job_history(by_section, media_items, offset, limit)


def _history_result(uid, item):
    """Provide the version shown now. Downloads are by immutable media ID or the full text in this response."""
    core.board_result(state.DB, uid, item, HISTORY_TABLES,
                      (protected_policy.record, protected_policy.media_is_protected, lock_policy.require_media),
                      (ocr._private_scan, ocr._text, translate.joined))


@router.post("/history")
async def job_history(query: HistoryQuery, request: Request):
    uid, digest = request.state.user.id, request.state.digest
    hidden = lock_policy.hidden(digest)
    queues = {}
    rows = await history(uid, hidden, 13, (query.page-1)*12, query.id, None if query.id else queues)
    if query.id and any(row["section"] == "media" for row in rows):
        import media_workbench
        folder, job = media_workbench.owned(request, query.id)
        info = await asyncio.to_thread(media_workbench.describe, folder, job, details=True)
        core.board_history_details(rows, info)
    auth.recheck(request)
    return core.board_history_page(rows, queues, lock_policy.hidden(digest), 12, uid, bool(query.id), _history_result)


@router.get("")
async def list_jobs(request: Request, since: "float | None" = None, visible: "bool | None" = None,
                    seen: "float | None" = None):
    """`visible` — страница сессии на экране (1) или ушла с него (0): готовность заданий push и ntfy ей не шлют
    (`push.screen`); прежняя страница его не шлёт — уведомления как раньше."""
    uid, now = request.state.user.id, clock.NOW()
    if visible is not None:
        push.screen(request.state.digest, visible)
    window_start, after = core.job_window(now, seen, since, JOBS_RECENT_SEC, JOBS_VISIT_MAX_SEC)
    hidden = lock_policy.hidden(request.state.digest)
    items = core.board_sections(
        state.DB, uid, after, hidden, (STATES, CANCEL, MODEL_NAMES, TEXT_TITLES, RUNNING),
        (images, videos, transcripts, ocr, translate, speeches, chat),
        (lock_policy, push, mcp_sections.ACTIVE, _card, _item, clock.NOW),
        (TERMINAL, FINISHED_MAX, SPEECH_TITLE, JOBS_RECENT_SEC))
    if "media" not in hidden:
        items.extend(await asyncio.to_thread(_workbench_items, uid, after))
        hidden = lock_policy.hidden(request.state.digest)
    running, finished, subscribed = core.board_overview(state.DB, uid, request.state.digest, items,
                                                        hidden, _chat, FINISHED_MAX)
    return {"now": now, "window_start": window_start, "running": running, "waiting": _waiting(uid, hidden, now),
            "finished": finished, "push": subscribed}


def _waiting(uid, hidden, now):
    return core.board_waiting(state.DB, uid, hidden, now, chat_pending.PENDING_TTL_SEC,
                              (bridge.CARDS, bridge.LINKS, project_access.role), owui_link.WAITING)
