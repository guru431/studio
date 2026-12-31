"""PIN-protected, revocable chat snapshots. Public secrets travel only in request bodies.

The link token lives in the URL fragment (never Apache's request log). A successful
PIN check grants a separate, expiring read token, never a Studio account session.

Снимок переписки хранится только шифром STUDIO_DATA_KEY (`chat_shares.sealed`, db.SHARES_36), как токены
подключений: в базе и ночных копиях открытого текста нет. В прежнем столбце `snapshot` — заглушка `PLACEHOLDER`,
её прежний код (откат) покажет вместо снимка. Открытые снимки (до шага 36 или прежнего кода) шифрует `seal()` при
старте. Сменили ключ данных — снимок не расшифровать: ссылка «недоступна», владелец создаёт новую.

Срок ссылки — `days` при создании (1, 7, 30 дней или бессрочно, по умолчанию `DAYS_DEFAULT`): истёкшая удаляется
со снимком при первом же обращении к ссылкам или старте. Неверные PIN считаются и без окна (`fails`): `FAILS_MAX`
отзывает ссылку, владельцу — push/ntfy без содержимого и `share_locked` в журнале безопасности.

Кроме чатов — запись другого раздела (`ITEMS`, шаг 69): расшифровка, перевод, скан, картинка, ролик, чат «Озвучки»
(шаг 82); снимок — `item_snapshot`, маршруты — `…/<id>/share` под префиксом раздела (блокировка раздела — та же).
Переписка Open WebUI — свой вид `OWUI` (снимок и маршруты — owui_share.py). «Обновить снимок» (PUT) заменяет
содержимое под тем же адресом, сроком и PIN, счётчики остаются.
"""
import logging
import uuid

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, StrictBool, field_validator

import auth
import chat
import claude_code
import clock
import images
import media
import lock_policy
import mcp_sections
import ocr
import operations
import owui
import protected_policy
import push
import security
import security_log
import speeches
import state
from http_json import JSONResponse
from studio_native import core, execute
import transcripts
import translate
import videos

log = logging.getLogger("studio")
router = APIRouter()
PIN_FAILS = 5
IP_ATTEMPTS = 30
LOCK_SEC = 900
#: все неверные PIN ссылки, без окна: пауза LOCK_SEC сдерживает темп, а этот предел — сам подбор (4 цифры)
FAILS_MAX = 50
#: срок ссылки в днях; None — бессрочно. Неделя по умолчанию: ссылку обычно открывают в первые дни, а снимок
#: переписки и подбор PIN не должны жить дольше нужного — бессрочную владелец выбирает явно
DAYS = (1, 7, 30)
DAYS_DEFAULT = 7
#: в прежнем столбце `snapshot`: прежний код (откат) отдаст получателю это вместо зашифрованной переписки
PLACEHOLDER = {"title": "Ссылка недоступна", "messages": [{
    "role": "assistant", "attachments": [], "text": "Эту ссылку создала более новая версия Студии, и сейчас её не "
    "открыть. Попросите владельца прислать ссылку заново."}]}
PLACEHOLDER_RAW = core.json_encode(PLACEHOLDER, ensure_ascii=False, separators=(",", ":"))
VIEW_SEC = 8 * 3600
MAX_MESSAGES = 10000
MAX_SNAPSHOT = 16 * 1024 * 1024
PUBLIC_BODY_MAX = 4096
PUBLIC_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                  "X-Robots-Tag": "noindex, nofollow, noarchive"}
#: записи других разделов, которыми делятся ссылкой (шаг 69): таблица (`chat_shares.item_kind`) → раздел (блокировка,
#: «Доступы и ссылки», журнал) и префикс маршрутов раздела. Окончательное удаление записи уносит ссылку триггером
#: (db.SHARES_69), запись в корзине — `LIVE`
ITEMS = {"transcripts": ("transcribe", "/api/transcripts"), "translations": ("translate", "/api/translate"),
         "scans": ("ocr", "/api/ocr"), "images": ("photo", "/api/images"), "videos": ("video", "/api/videos"),
         "speeches": ("speech", "/api/speeches"),
         # чат «Озвучки» (шаг 82): группа записей с одним `speeches.chat_id`, `item_id` — этот chat_id
         "speech_chats": ("speech", "/api/speeches/chats")}
#: своя запись не из корзины, иначе 404 (`_row` раздела; у чата «Озвучки» — его записи)
_ROWS = {"transcripts": transcripts._row, "translations": translate._row, "scans": ocr._row, "images": images.share_row,
         "videos": videos.share_row, "speeches": speeches._row, "speech_chats": speeches._chat_rows}
GALLERY_FEEDS = {"images": images.MCP_PHOTOS, "videos": videos.MCP_VIDEOS}
#: переписка Open WebUI (шаг 82, owui_share.py): свой `item_kind`, а не вид «как у Агентов» — прежний код (откат) его
#: не знает и ссылку не открывает; `item_id` — "<owui_accounts.id>:<id чата>"
OWUI = "owui"
#: вид записи ссылки → раздел (блокировка, «Доступы и ссылки», журнал)
SECTIONS = {kind: section for kind, (section, _) in ITEMS.items()} | {OWUI: "owui"}


async def public_guard(request: Request, call_next):
    """Bound anonymous JSON before FastAPI parses it, including chunked requests (`/share/*` and `/f/*`, my_files)."""
    return await execute(core.chat_public_guard(request, call_next))


class RefreshIn(BaseModel):
    """«Обновить снимок»: то же содержимое, что при создании, — без PIN и срока (они у ссылки остаются)."""
    title: str = Field(default="Чат", max_length=200)
    #: рассуждение модели обычного чата — черновик, который владелец обычно не перечитывал: только по выбору
    reasoning: StrictBool = False
    #: запись раздела: приложить исходный файл (запись разговора, исходный документ) — только по выбору
    source: StrictBool = False
    preview: StrictBool = False
    expected_snapshot: str | None = Field(None, max_length=64)


class ShareIn(RefreshIn):
    pin: str = Field(strict=True, pattern=r"^[0-9]{4}$", min_length=4, max_length=4)
    days: int | None = Field(default=DAYS_DEFAULT, strict=True)

    @field_validator("days")
    @classmethod
    def _days(cls, value):
        return core.dialog_share_days(value, DAYS)


class UnlockIn(BaseModel):
    token: str = Field(strict=True, pattern=r"^[A-Za-z0-9_-]{43}$", max_length=43)
    pin: str = Field(strict=True, pattern=r"^[0-9]{4}$", min_length=4, max_length=4)


class ReadIn(BaseModel):
    access: str = Field(strict=True, pattern=r"^[A-Za-z0-9_-]{43}$", max_length=43)


class FileIn(ReadIn):
    file: str = Field(pattern=r"^[0-9a-f]{32}$", max_length=32)


def _refuse(status=404, code="share_gone", message="ссылка недоступна или отключена"):
    return HTTPException(status, {"code": code, "message": message}, headers=PUBLIC_HEADERS)


def _gone():
    """«Обновить снимок» без ссылки: её отключили или она истекла — создать новую."""
    raise _refuse(404, "share_gone", "ссылка отключена или истекла — создайте новую")


def _owner_open(request: Request, section: str) -> None:
    core.dialog_share_owner(request, section, auth, lock_policy.locked, operations.check, _refuse)


def _expire() -> None:
    """Истёкшие ссылки — прочь вместе со снимком, читателями и списком файлов (каскад)."""
    core.dialog_expire_links(state.DB, clock.NOW())


def seal() -> int:
    """При старте: снимки открытым текстом — шифром, на их место — заглушка. secure_delete на время записи: SQLite
    обнулит освобождённые страницы с прежним текстом, а не оставит их в файле базы и её копиях."""
    return core.chat_seal_snapshots()


def disown() -> int:
    """При старте: ссылки на агентские чаты, созданные не владельцем компьютера (участник проекта прежним кодом
    или до отката), — прочь. Владелец их не видел и не мог отключить, а уникальный индекс `chat_shares_agent`
    не давал ему поделиться тем же чатом."""
    return core.chat_disown_snapshots()


def _own_computer(request: Request, aid: int) -> None:
    """Ссылку на агентский чат создаёт и отзывает только владелец компьютера: участник проекта видит его чаты,
    но публиковать их наружу от своего имени не может (docs/architecture/access.md «Данные и журнал»)."""
    core.dialog_agent_owner(request, aid, claude_code.own_agent, _refuse)


def _owned(request: Request, *, chat_id=None, agent_id=None, project=None, session_id=None, engine=None,
           item_kind=None, item_id=None):
    source = chat_id, agent_id, project, session_id, engine, item_kind, item_id
    return core.dialog_owned_link(state.DB, request.state.user.id, source, clock.NOW())


def _detail(agent_id, item_kind) -> str:
    """Код подробности журнала: `chat`, `code` или раздел записи (`SECTIONS`)."""
    return core.dialog_share_detail(agent_id, item_kind, SECTIONS)


_inventory = core.share_inventory


def _published(row):
    return core.dialog_published(row, security.decrypt)


def share_url(request: Request, token: str) -> str:
    import site_https

    origin = auth.request_origin(request) or site_https.origin() or state.CFG.origin.rstrip("/")
    return origin + "/share#" + token


def _out(row, request: Request) -> dict:
    return core.dialog_link_card(row, request, security.decrypt, InvalidToken, share_url, _inventory)


def _encode(snapshot: dict) -> str:
    return core.chat_encode_snapshot(snapshot)


async def _store(request: Request, body: RefreshIn, snapshot: dict, expected, files=(), *, refresh=False, **source):
    """Создать ссылку (новый адрес, PIN и срок; прежняя отзывается) или, `refresh`, заменить снимок и файлы
    `expected` под тем же адресом, сроком и PIN — счётчики открытий и неверных PIN остаются."""
    return await execute(core.chat_save_share(request, body, snapshot, expected, files, refresh, source))


def _journal(request: Request, kind: str, source: dict) -> None:
    security_log.record(request.state.user.id, kind, detail=_detail(source.get("agent_id"), source.get("item_kind")),
                        digest=request.state.digest, ip=auth.client_ip(request))


@router.get("/api/chats/{chat_id}/share")
async def chat_share(chat_id: str, request: Request):
    return core.chat_owned_share(request, chat_id, None, False)


def regular_snapshot(user_id: int, chat_id: str, reasoning: bool = True) -> tuple[dict, list[str]]:
    """Снимок обычного чата; `reasoning=False` — без рассуждения модели (ссылка по умолчанию). Диалог, где сработал
    защищённый источник, — 409 `protected` (`chat.unprotected`): ни ссылки, ни экспорта, ни архива."""
    return core.chat_regular_snapshot(user_id, chat_id, reasoning)


@router.post("/api/chats/{chat_id}/share", status_code=201)
async def create_chat_share(chat_id: str, body: ShareIn, request: Request):
    return await execute(core.chat_publish_snapshot(request, body, chat_id, False))


@router.put("/api/chats/{chat_id}/share")
async def refresh_chat_share(chat_id: str, body: RefreshIn, request: Request):
    return await execute(core.chat_publish_snapshot(request, body, chat_id, True))


@router.delete("/api/chats/{chat_id}/share", status_code=204)
async def revoke_chat_share(chat_id: str, request: Request):
    core.chat_owned_share(request, chat_id, None, True)


def _agent_source(request, aid, pid, session_id):
    return core.chat_share_agent_source(request, aid, pid, session_id)


@router.get("/api/code/agents/{aid}/projects/{pid}/chats/{session_id}/share")
async def agent_share(aid: int, pid: str, session_id: str, request: Request):
    return await execute(core.chat_agent_link(request, aid, pid, session_id, False))


#: картинок истории, которые ссылка «Поделиться» дочитывает у моста (по просьбе `history_image` на каждую)
SHARE_IMAGES_MAX = 50


async def _history_images(request: Request, aid: int, pid: str, session_id: str, snapshot: dict, wanted: list) -> None:
    """Байты картинок истории — в снимок ссылки, пока он не больше `MAX_SNAPSHOT`; не вошедшие остаются
    `{name, missing: true}` — получатель видит, что картинка была. Мост без `hello.history_images` — все заглушки."""
    await execute(core.chat_history_images(request, aid, pid, session_id, snapshot, wanted))


UNREADABLE = "Историю этой версии DeepSeek Harness студия пока не читает"
OTHER_FOLDER = "Папка этого чата DeepSeek Harness не совпадает с проектом — историю студия не показывает"


def unreadable(data) -> None:
    """Мост не прочёл историю (`notice`, DeepSeek Harness): пустой снимок не делаем — 409 со словами заметки."""
    if notice := core.dialog_share_notice(data, OTHER_FOLDER, UNREADABLE):
        raise _refuse(409, "history_unavailable", notice)


async def agent_snapshot(request: Request, aid: int, pid: str, session_id: str, title: str, *,
                         images: bool = False) -> dict:
    """Снимок агентского чата. `images` — ссылка «Поделиться»: картинки истории дочитываются у моста
    (`_history_images`); экспорт их не читает."""
    return await execute(core.chat_agent_snapshot(request, aid, pid, session_id, title, images))


@router.post("/api/code/agents/{aid}/projects/{pid}/chats/{session_id}/share", status_code=201)
async def create_agent_share(aid: int, pid: str, session_id: str, body: ShareIn, request: Request):
    return await execute(core.chat_publish_agent(request, body, aid, pid, session_id, False))


@router.put("/api/code/agents/{aid}/projects/{pid}/chats/{session_id}/share")
async def refresh_agent_share(aid: int, pid: str, session_id: str, body: RefreshIn, request: Request):
    return await execute(core.chat_publish_agent(request, body, aid, pid, session_id, True))


@router.delete("/api/code/agents/{aid}/projects/{pid}/chats/{session_id}/share", status_code=204)
async def revoke_agent_share(aid: int, pid: str, session_id: str, request: Request):
    await execute(core.chat_agent_link(request, aid, pid, session_id, True))


def _media(uid: int, media_id) -> "dict | None":
    """Файл записи для снимка — `{file, name, mime}` (получатель берёт его `/share/file` по read-токену); нет — None."""
    return core.dialog_shared_media(state.DB, uid, media_id)


def _not_ready(message: str) -> HTTPException:
    return HTTPException(409, {"code": "running", "message": message})


def _shareable_row(kind, uid, item_id):
    return core.chat_shareable(kind, uid, item_id)


async def item_snapshot(uid: int, kind: str, item_id: str, source: bool = False) -> tuple[dict, list[str]]:
    """Снимок записи раздела (`ITEMS`) и id его файлов. Что видит получатель: у расшифровки — реплики с собеседником
    и временем (с правками владельца), у перевода — исходный текст и перевод, у скана — текст страниц, у картинки и
    ролика — сам файл, промпт и модель, у чата «Озвучки» — готовые записи по порядку (текст, голос, mp3; запись
    вне `speeches.TERMINAL` — 409 `running`). `source` — ещё исходный файл записи (запись разговора, документ) для
    скачивания. `messages` — заглушка `PLACEHOLDER`: её покажет прежний код (откат), новый смотрит `item`."""
    return await execute(core.chat_item_snapshot(uid, kind, item_id, source))


def _item_routes(kind: str) -> None:
    """`GET/POST/PUT/DELETE <префикс раздела>/<id>/share`: под префиксом раздела маршрут закрывает та же блокировка
    раздела (lock_policy.blocks), что и саму запись."""
    path = ITEMS[kind][1] + "/{item_id}/share"

    async def get_share(item_id: str, request: Request):
        return core.chat_owned_share(request, item_id, kind, False)

    async def create_share(item_id: str, body: ShareIn, request: Request):
        return await execute(core.chat_publish_item(request, body, kind, item_id, False))

    async def refresh_share(item_id: str, body: RefreshIn, request: Request):
        return await execute(core.chat_publish_item(request, body, kind, item_id, True))

    async def revoke_share(item_id: str, request: Request):
        core.chat_owned_share(request, item_id, kind, True)

    router.add_api_route(path, get_share, methods=["GET"], name=f"{kind}_share")
    router.add_api_route(path, create_share, methods=["POST"], status_code=201, name=f"create_{kind}_share")
    router.add_api_route(path, refresh_share, methods=["PUT"], name=f"refresh_{kind}_share")
    router.add_api_route(path, revoke_share, methods=["DELETE"], status_code=204, name=f"revoke_{kind}_share")


for _kind in ITEMS:
    _item_routes(_kind)


@router.api_route("/share", methods=["GET", "HEAD"])
async def share_page():
    return HTMLResponse(auth.page("share.html"), headers=PUBLIC_HEADERS)


def _same_origin(request):
    core.chat_share_origin(request)


#: ссылка обычного чата в корзине «недоступна», после «Вернуть» — снова открывается (строка и снимок — на месте);
#: чата, где сработал защищённый источник (`chats.protected_used`), — «недоступна» с того же мгновения и навсегда;
#: ссылка записи раздела (`ITEMS`) — так же, пока запись в корзине; чата «Озвучки» — пока у него нет живых записей;
#: переписки Open WebUI — пока учётка Open WebUI подключена. Вид, которого здесь нет, недоступен — так прежний код
#: (откат) не открывает ссылки новых видов
_ALIVE, LIVE = core.share_live_filter(GALLERY_FEEDS, protected_policy.record_sql)


def _public_share(token_hash):
    return core.chat_share_access(token_hash)


def _open(row, pin: str) -> "dict | None":
    """В потоке: верен ли PIN и, если да, снимок (scrypt и расшифровка многомегабайтного шифра — мимо цикла
    событий). Снимок не расшифровать (сменили STUDIO_DATA_KEY) — `_refuse`, как отозванную ссылку."""
    return core.dialog_share_open(row, pin, security.verify_password, _published, InvalidToken, _refuse)


def _wrong_pin(request: Request, row, reserved: int) -> None:
    """Неверный PIN: в журнал владельца (повторы свернёт security_log), общий счёт ссылки; FAILS_MAX — отзыв."""
    core.chat_share_pin_failed(request, row, reserved)


@router.post("/share/unlock")
async def unlock(body: UnlockIn, request: Request):
    result = await execute(core.chat_unlock_share(request, body, (VIEW_SEC, LOCK_SEC, IP_ATTEMPTS, PIN_FAILS)))
    return JSONResponse(result, headers=PUBLIC_HEADERS)


def _visitor(access):
    return core.chat_share_visitor(access)


@router.post("/share/check", status_code=204)
async def check_access(body: ReadIn, request: Request):
    _same_origin(request)
    _visitor(body.access)
    return Response(status_code=204, headers=PUBLIC_HEADERS)


@router.post("/share/file")
async def shared_file(body: FileIn, request: Request):
    return await execute(core.chat_shared_download(body, request))
