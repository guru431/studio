"""Файлы между чатом и MCP (спека 2026-11-21-studio-source-foundation-design, §5 и §7a п. 1, 3, 4).

1. Вложения и медиа диалога получают только серверы действующего набора диалога, у чьего `artifact_upload` есть
   пометка `_meta["studio/chat-files"] = {"max_bytes": N}` (`mcp_sources.chat_files`), и только с согласием
   пользователя на пару «диалог, сервер»: `chats.mcp_file_consent` `{sid: stamp}` (`mcp_sources.stamp` шифра
   ключа), и только если `artifact_upload` проходит классификацию хода (`_blocked`: веб-инструмент — при
   «Интернете» и без флажка «Веб только через Cleaner», «с подтверждением» — явно включённый). Предел сервера — не больше MEDIA_MAX (`limit_of`).
   Новый сервер, сменённый адрес или ключ требуют нового согласия; «Не передавать» хранит `REFUSED` +
   stamp — запрос больше не повторяется, пока сервер тот же. Без согласия `sync` ничего не грузит: модель
   получает имена файлов «есть, но не переданы», лента — шаг с `consent` (кнопки на странице).
2. `sync` в `chat.StreamTask._read` после `discover`: PER_TURN новейших вложений (кроме отклонённых моделью
   ходов — `chat._refused_turns`) и PER_TURN новейших медиа диалога; свежая загрузка с тем же stamp моложе
   UPLOAD_TTL_SEC (`mcp_uploads`, `mcp_media_uploads`) не повторяется; на ход — не больше SYNC_BYTES и SYNC_SEC,
   остальное — заметка модели. Перед каждой загрузкой — заново доступ (группы), включённость, stamp, набор
   диалога (`mcp_off`), `mcp_tools_off` и согласие. Сбой — шаг-ошибка, ход идёт.
3. Звук и видео — `POST /api/chats/{chat_id}/media` (таблица `chat_media`, файл — медиа учётки): до приёма байтов
   нужен сервер с пометкой и согласием, размер — не больше наибольшего его `max_bytes`; серверу уходит файл,
   который вмещает его предел. Модели — только имя.
4. Файлы результатов (`result_files`) — в шаге `{sid, stamp, files: [{aid, mime, name}]}`; странице — только имя
   и тип (`web.public`). Скачивание сверяет диалог, шаг, доступ к серверу и stamp: адрес или ключ сменились — 404.

Журнал — только id и числа: ни имён файлов, ни путей на сервере.
"""
import asyncio
import logging
from types import SimpleNamespace
import uuid
from urllib.parse import unquote

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

import access
import auth
import chat
import chat_system
import cleaner_route
import clock
import documents
import forms
import lock_policy
import mcp_client
import mcp_sections
import mcp_sources
import media
import operations
import protected_policy
import state
from studio_native import core, execute

log = logging.getLogger("studio")
router = APIRouter(prefix="/api")

UPLOAD_TTL_SEC = 72000                       # загрузка на сервер считается живой столько
PER_TURN = 10                                # новейших вложений (и отдельно медиа) диалога на ход
SYNC_BYTES = 256 << 20                       # байтов загрузок на ход, все серверы вместе
SYNC_SEC = 120                               # загрузки хода начинаются не позже стольких секунд от первой
MEDIA_MAX = 64 << 20                         # потолок `max_bytes` сервера: тело загрузки (Apache) и память `sync`
RESULT_FILES = 16                            # файлов результата на шаг
RESULT_COPY_SEC = 120
RESULT_COPY_FAILED = "Часть файлов MCP не удалось сохранить в проекте. Ссылка на сервер MCP остаётся под ответом."
DOCUMENT_TOOLS = {
    "create_docx": (".docx",), "create_xlsx": (".xlsx",), "convert_document": (".docx", ".xlsx", ".pdf", ".odt"),
    "pdf_merge": (".pdf",), "pdf_rotate": (".pdf",), "pdf_delete_pages": (".pdf",), "pdf_compress": (".pdf",),
}
NAME_MAX = 255
REFUSED = "refused:"                         # «Не передавать»: `chats.mcp_file_consent[sid]` = REFUSED + stamp
UPLOAD = "artifact_upload"
CONFIRM = "confirm"                          # итог `_blocked`: загрузка «с подтверждением» не включена в диалоге
CLEANER = "cleaner"                          # итог `_blocked`: веб-загрузка при флажке «Веб только через Cleaner»

NO_CONSENT = "Файлы диалога не переданы серверу «{0}» без согласия пользователя"
NOT_SENT = "Файлы диалога есть, но не переданы серверу «{0}» без согласия пользователя: {1}."
BLOCKED_WEB = "Файлы диалога не переданы серверу «{0}»: его загрузка файлов работает только при включённом «Интернете»."
BLOCKED_CONFIRM = ("Файлы диалога не переданы серверу «{0}»: его загрузка файлов — с подтверждением и не включена "
                   "в диалоге.")
BLOCKED_CLEANER = ("Файлы диалога не переданы серверу «{0}»: администратор разрешает веб-инструменты только через "
                   "Cleaner, а файлы уходят на сервер мимо Cleaner.")
ON_SERVER = "Файлы диалога на сервере «{0}»:"
TOO_BIG = "файл «{0}» не передан: больше предела сервера ({1} МиБ)"
LEFT = "файл «{0}» не передан: предел хода"
CHANGED = "файл «{0}» не передан: доступ к серверу или настройки диалога изменились"
FAILED = "файл «{0}» не передан: сбой загрузки"
MISSING = "файл «{0}» не передан: его нет в хранилище"
NO_SERVER = ("Звук и видео можно приложить, когда в диалоге включён MCP, принимающий файлы чата, и вы разрешили "
             "передать ему файлы")
MEDIA_BIG = "Файл больше {0} МиБ — предела MCP этого диалога"
NOT_MEDIA = "Приложите звук или видео"
GONE = mcp_sections.GONE_FILE
_UPLOAD_LABELS = {
    "tool": UPLOAD, "refused": REFUSED, "error": NO_CONSENT, "not_sent": NOT_SENT,
    "blocked": {mcp_client.WEB_OFF: BLOCKED_WEB, CLEANER: BLOCKED_CLEANER}, "confirm": BLOCKED_CONFIRM,
    "on_server": ON_SERVER, "too_big": TOO_BIG, "failed": FAILED, "left": LEFT, "changed": CHANGED, "missing": MISSING,
}


def limit_of(found) -> "int | None":
    """Предел файлов чата сервера с каталогом `found`: `mcp_sources.chat_files`, не больше MEDIA_MAX
    (файл, его base64 и тело JSON — в памяти службы); пометки нет — None."""
    return core.mcp_upload_limit(found, MEDIA_MAX)


def upload_tool(found) -> dict:
    return core.mcp_media_tool(found, UPLOAD)


_consent = core.mcp_dialog_consent


consent_state = core.mcp_consent_state


media_of = core.mcp_dialog_media_rows


# Перед отправкой заново сверяем группы, назначение, отметку Cleaner,
# политику инструмента и согласие для того же отпечатка подключения.
_candidates = core.mcp_upload_candidates
_blocked = core.mcp_upload_blocked
_allowed = core.mcp_upload_allowed


def _line(name: str, path: str, aid: str) -> str:
    """Строка о файле на сервере: имя и путь — от пользователя и сервера, через `chat_system.clean`."""
    return core.mcp_file_line(name, path, aid, chat_system.clean)


async def sync(task, servers) -> tuple[list[str], list[dict]]:
    """Файлы диалога на серверы хода `task` (`chat.StreamTask`); `servers` — (строка, сессия, каталог) ответивших
    серверов (`mcp_client.Tools.found`). Итог — строки для модели (кусок 5, `chat_system.mcp_block`) и шаги ленты
    (ошибки загрузки; запрос согласия — шаг с `consent: {server_id, files}`)."""
    return await execute(core.mcp_sync_attachments(task, servers))


def result_files(result: dict) -> list[dict]:
    """Файлы результата инструмента: `structuredContent.artifacts` или `structuredContent.result.artifacts` по
    проверкам `mcp_sections.present` (id `art_…`, путь передачи по контракту), не больше RESULT_FILES."""
    return core.result_files(result, mcp_sections.TICKET_MIME, RESULT_FILES)


def _valid_output(path, tool):
    return core.valid_output(path, tool, DOCUMENT_TOOLS)


def document_result(tool, text):
    """Spark сообщает путь созданного документа первой строкой ответа инструмента."""
    return core.document_result(tool, text, DOCUMENT_TOOLS)


chat_result = core.mcp_chat_result
chat_result_servers = core.mcp_chat_result_servers


_NO_RANGE = SimpleNamespace(headers={})
_PATH_MIME = {".docx": media.DOCX, ".pdf": "application/pdf", ".md": "text/markdown"}


async def _result_response(uid, server, tool, entry, request):
    return await execute(core.mcp_result_response(uid, server, tool, entry, request))


_copy_server = core.mcp_copy_server


async def keep_results(task, step):
    """Keep MCP outputs in the project while they are still available at their source."""
    await execute(core.mcp_keep_results(task, step))


# ---- API -------------------------------------------------------------------------------------------------

class ConsentIn(BaseModel):
    server_id: int
    allow: bool


@router.post("/chats/{chat_id}/mcp-consent")
async def set_consent(chat_id: str, body: ConsentIn, request: Request):
    """«Передать» / «Не передавать» файлы диалога серверу: согласие — на текущий stamp сервера. Чужой, закрытый
    группами или выключенный сервер — 404."""
    return core.mcp_save_consent(request.state.user.id, chat_id, body)


async def media_limit(uid: int, row) -> "int | None":
    """Наибольший предел (`limit_of`: `max_bytes`, не больше MEDIA_MAX) серверов действующего набора диалога с
    пометкой `studio/chat-files`, согласием и `artifact_upload`, который предлагается при нынешних «Интернете» и
    подтверждении (`_blocked`); каталог — из кэша `mcp_sources`, не ответивший сервер пропускается; таких нет — None."""
    return await execute(core.mcp_chat_upload_limit(uid, row))


@router.post("/chats/{chat_id}/media", status_code=201)
async def upload_media(chat_id: str, request: Request):
    """Звук или видео диалога для MCP: тело — сам файл (`Content-Type` — его тип, имя — `X-Studio-Name`). До приёма
    байтов — сервер с пометкой и согласием (иначе 409) и размер не больше его предела (иначе 413)."""
    return await execute(core.mcp_upload_chat_media(request.state.user.id, chat_id, request))


@router.delete("/chats/{chat_id}/media/{item_id}", status_code=204)
async def delete_media(chat_id: str, item_id: str, request: Request):
    """Медиа диалога — в корзину (`deleted`, trash.py); строка и файл — до `purge_media`."""
    core.mcp_recycle_chat_media(request.state.user.id, chat_id, item_id)


async def purge_media(user_id: int, item_id: str) -> None:
    """Окончательно: строка медиа диалога (загрузки на MCP — каскадом) и файл, если на него никто не ссылается.
    Строки уже нет — ничего."""
    await execute(core.mcp_purge_chat_media(user_id, item_id))


@router.get("/chats/{chat_id}/messages/{message_id}/files/{step}/{n}")
async def result_file(chat_id: str, message_id: str, step: int, n: int, request: Request, preview: bool = False):
    """Файл результата MCP под ответом: диалог учётки, шаг с файлами, сервер открыт учётке и включён, его адрес и
    ключ — те же, что при результате (`stamp`); иначе 404."""
    return await execute(core.mcp_deliver_result(request, chat_id, (message_id, step, n), preview))
