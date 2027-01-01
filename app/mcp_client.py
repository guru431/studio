"""Личные и общие HTTP-подключения MCP, Streamable HTTP и инструменты чата.

Адреса проходят ту же SSRF-проверку и закрепление DNS, что подключения моделей.
Ключи — шифром в базе, запросы/ответы и заголовки никогда не пишутся в журнал.
Общие серверы (`user_id IS NULL`) учётка видит по группам доступа (access.py): закрытый — как отсутствующий,
закрытый инструмент — не предлагается модели и не вызывается. Каждый запрос к общему серверу несёт
`X-Studio-User` — непрозрачный идентификатор учётки, свой у каждого сервера (`access.studio_user`); личным — не
отправляется.
"""

import asyncio
import logging
import re
from types import SimpleNamespace
from typing import Literal

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
import httpx

import access
import cleaner_route
import image_upload
import mcp_sources
import mcp_catalog_policy
import protected_policy
import security
import state
import connections  # Загрузить Connection до upstream: его аннотации участвуют в цикле импорта.
import upstream
from studio_native import core, execute

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/mcp")
CATALOG_FAILED = "Список инструментов MCP не прочитан"
MAX_SERVERS = 16
MAX_TOOLS = 128
LOCAL_MAX_TOOLS = 32                         # инструментов MCP запроса локальной модели (`sections.is_local`)
DESCRIPTION_MAX = 4000                       # знаков описания инструмента в запросе к модели
LOCAL_DESCRIPTION_MAX = 1000                 # то же локальной модели
CALL_MAX = 64                                # имя функции для модели (`tool_name`)
SERVER_PART = 24                             # знаков имени сервера в имени функции
MAX_BYTES = 1024 * 1024
TIMEOUT = 30
DISCOVER_SEC = 60                            # срок списка инструментов одного сервера в ходе чата
PROMPTS_MAX = 32                             # подсказок сервера в каталоге
NAME = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
PROMPT_TITLE_MAX = 120
PROMPT_DESCRIPTION_MAX = 300
PROMPT_ARGUMENTS_MAX = 16
PROMPT_TEXT_MAX = 20_000                     # текст сообщений `user` из prompts/get
RESOURCES_MAX = 64                           # ресурсов сервера из resources/list
RESOURCE_URI_MAX = 2048
RESOURCE_MAX = 1024 * 1024                   # текст ресурса из resources/read, байт UTF-8
PROTOCOL = "2025-06-18"
FORBIDDEN = {"host", "cookie", "content-length", "transfer-encoding", "connection", "content-type", "accept",
             "mcp-session-id", "mcp-protocol-version", "x-studio-user"}


require_destination = core.mcp_require_destination


def refused(message, code="mcp", status=409):
    return HTTPException(status, {"code": code, "message": message})


class ServerIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=1, max_length=2048)
    token: str | None = Field(default=None, max_length=8192)
    # Значение null — оставить сохранённое значение заголовка с тем же именем (`detail` значения не отдаёт).
    headers: dict[str, str | None] | None = Field(default=None, max_length=32)
    enabled: bool = True
    #: «Защищённый источник» (только общие): после успешного вызова его инструмента диалог без «Интернета»
    #: и ссылок в аргументах (`chat.StreamTask._calls`)
    protected: bool = False
    #: «В диалоге по умолчанию» (смысл — только у общих): выключенный входит в диалог, только когда его включат там
    #: (`chats.mcp_ids`, `mcp_sources.dialog_servers`)
    dialog_default: bool = False
    default_new_tool_policy: Literal["inherit", "confirm", "deny"] | None = None


# Для общих серверов ядро проверяет доступ учётки перед чтением.
# Из подробностей наружу выходят только имена сохранённых заголовков.
_gate = core.mcp_visible_clause
row = core.mcp_visible_server
secret = core.mcp_server_credentials
servers = core.mcp_visible_servers
selected = core.mcp_choose_servers
present = core.mcp_existing_servers
_address = core.mcp_server_address
list_for = core.mcp_server_cards
_save_for = core.mcp_write_server
detail_for = core.mcp_server_settings
delete_for = core.mcp_remove_server


def create_for(uid, body):
    return _save_for(uid, None, body)


def update_for(uid, sid, body):
    return _save_for(uid, sid, body)


async def check_for(uid, sid, *, actor=None):
    """«Проверить» — и выключенный сервер: проверить его до включения. `uid` — владелец (None — общий),
    `actor` — учётка, от чьего имени идёт запрос к общему серверу (`X-Studio-User`; администратор панели)."""
    return await execute(core.mcp_probe(uid, sid, actor))


async def review_catalog(sid, actor, expected=None, *, recheck):
    return await execute(core.mcp_review_source(sid, actor, expected, recheck))


@router.get("")
async def list_servers(request: Request):
    return list_for(request.state.user.id)


@router.post("", status_code=201)
async def create(body: ServerIn, request: Request):
    return create_for(request.state.user.id, body)


class PromptIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    arguments: dict[str, str] = Field(default_factory=dict, max_length=PROMPT_ARGUMENTS_MAX)


def _hint_settings():
    return mcp_sources.PUBLIC_WEB_TOOLS, mcp_sources.CONFIRM_MESSAGE_MAX, mcp_sources.CONFIRM_WHEN_MAX


async def catalog_for(uid, refresh=False):
    """Серверы учётки для окна MCP диалога: `state` — `off` (выключен, не опрашивается), `ok`, `error`
    (`message`); правила сервера, инструменты, открытые учётке группами (с пометками «интернет» и «с
    подтверждением» после политики администратора), подсказки, у общих — `dialog_default` («В диалоге по умолчанию»;
    false — сервер включают в диалоге вручную), объявленные контракты Studio (`contracts`:
    files, user_files, status — mcp_contracts). Опрос параллельно, каждый — до
    `mcp_sources.LIST_SEC`, из кэша; `refresh` — заново, если запись старше `mcp_sources.REFRESH_MIN_SEC`."""

    return await execute(core.mcp_catalog_cards(uid, servers(uid), refresh))


@router.get("/catalog")
async def catalog(request: Request, refresh: str = ""):
    return await catalog_for(request.state.user.id, refresh == "1")


@router.post("/{sid}/prompt")
async def prompt(sid: int, body: PromptIn, request: Request):
    """Текст подсказки сервера (`prompts/get`) — страница кладёт его в поле ввода."""
    return await execute(core.mcp_fetch_prompt(request.state.user.id, sid, body))


@router.get("/{sid}")
async def detail(sid: int, request: Request):
    return detail_for(request.state.user.id, sid)


@router.put("/{sid}")
async def update(sid: int, body: ServerIn, request: Request):
    return update_for(request.state.user.id, sid, body)


@router.delete("/{sid}", status_code=204)
async def delete(sid: int, request: Request):
    delete_for(request.state.user.id, sid)


@router.post("/{sid}/check")
async def check(sid: int, request: Request):
    return await check_for(request.state.user.id, sid)


class Session(core.McpSession):
    """HTTP-транспорт одной сессии MCP. Состояние согласования версии, каталог и счётчик запросов ведёт ядро."""

    async def rpc(self, method, params=None, *, notification=False, max_bytes=MAX_BYTES, timeout=TIMEOUT,
                  offered_tool=None, confirmed_contract=None, on_call=None):
        policy = offered_tool, confirmed_contract, on_call
        return await execute(core.mcp_rpc(self, method, params, notification, max_bytes, timeout, policy))

    async def initialize(self):
        await execute(core.mcp_handshake(self, PROTOCOL, refused))

    async def ensure(self):
        """Знакомство один раз на сессию: при каталоге из кэша сессию знакомит первый вызов инструмента."""
        await execute(core.mcp_ensure_session(self))

    async def _pages(self, kind, maximum):
        limits = PROMPT_TITLE_MAX, PROMPT_DESCRIPTION_MAX, PROMPT_ARGUMENTS_MAX, RESOURCE_URI_MAX
        return await execute(core.McpPages.collect(self, kind, maximum, limits, refused))

    async def tools(self):
        """Каталог инструментов до MAX_TOOLS с пометкой урезанного списка."""
        return await execute(core.mcp_session_tools(self, MAX_TOOLS))

    async def prompts(self):
        """Подсказки сервера (`prompts/list` с листанием): не больше PROMPTS_MAX, неверные пропускаются, длинные
        подписи обрезаются."""
        return await execute(core.mcp_session_entries(self, False))

    async def prompt(self, name, args):
        """Текст сообщений `user` подсказки (`prompts/get`), не длиннее PROMPT_TEXT_MAX."""
        return await execute(self.prompt_text(name, args, PROMPT_ARGUMENTS_MAX, PROMPT_TEXT_MAX, refused))

    async def resources(self):
        """Ресурсы сервера (`resources/list` с листанием): не больше RESOURCES_MAX словарей с `uri`-строкой."""
        return await execute(core.mcp_session_entries(self, True))

    async def read_resource(self, uri):
        """Текст ресурса `uri` (`resources/read`): текстовые части подряд, не больше RESOURCE_MAX байт UTF-8."""
        return await execute(self.resource_text(uri, RESOURCE_MAX, refused))

    async def close(self):
        await execute(core.mcp_disconnect(self))


TOOL_OFF = "Инструмент выключен в этом диалоге"
WEB_OFF = "«Интернет» выключен — инструмент MCP не вызван"
#: заметка хода (шаг `note`, не ошибка): {0} — предел инструментов запроса (`profiles.max_tools`) или списка сервера
TRIMMED = "Инструментов MCP больше {0} — часть этого сервера не предложена модели"
#: картинок из результата инструмента (блоки `image`) — во временный ключ шага `images` (chat.StreamTask._result_images)
RESULT_IMAGES = 4
RESULT_IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp")
RESULT_IMAGE_CHARS = (image_upload.MAX_UPLOAD + 2) // 3 * 4     # base64 картинки до image_upload.MAX_UPLOAD
#: предел ответа `tools/call`: одна картинка предельного размера (или несколько меньших) сверх обычного MAX_BYTES (иначе
#: результат с картинкой больше ~750 КБ base64 отвергался бы целиком вместе с текстом)
CALL_MAX_BYTES = RESULT_IMAGE_CHARS + MAX_BYTES
RESULT_TEXT_MAX = 60_000             # знаков текста результата в шаге (с structuredContent)
RPC_DEPTH_MAX = 60_000               # предел явного стека при разборе ответа
ONLY_IMAGES = "Инструмент MCP вернул изображение"
UPLOAD = "artifact_upload"           # как mcp_files.UPLOAD (mcp_files импортирует этот модуль)
#: строка аргумента со ссылкой: после защищённого источника такой вызов любого инструмента — отказ URL_REFUSED.
URL_REFUSED = "Ссылки в аргументах после защищённого источника запрещены"


def _rpc_json(data: bytes):
    """Разбор уже ограниченного ответа JSON-RPC, включая события SSE."""
    return core.mcp_decode(data, RPC_DEPTH_MAX)


def _json_head(value, room: int) -> str:
    """Начало ASCII JSON без рекурсии и без кодирования остатка результата."""
    return core.json_head(value, room) if room > 0 else ""


# Проверка всех ключей и значений JSON по правилам защищённого источника.
has_url = core.argument_url


def _unknown_tool(error, text=""):
    """Ответ сервера «нет такого инструмента»: JSON-RPC −32602 или слова в ответе-ошибке."""
    return core.unknown_tool(error, text)


def tool_name(server: str, tool: str, taken=()) -> str:
    """Имя функции инструмента для модели — одно и то же от хода к ходу: `mcp_<сервер>__<инструмент>`, не длиннее
    CALL_MAX, знаки `[A-Za-z0-9_-]`. Сервер — нижний регистр, кириллица по TRANSLIT, серии прочих знаков — `_`,
    первые SERVER_PART знаков, пусто — `server`; инструмент — транслитерация с сохранением регистра и прочие знаки `_`. Занятое в
    `taken` — с хвостом `_2`, `_3`… (основа короче на длину хвоста)."""
    return core.tool_name(server, tool, taken, SERVER_PART, CALL_MAX)


class Tools(core.McpTools):
    """Инструменты MCP хода: `ids` — действующий набор диалога (`mcp_sources.dialog_servers`, явные первыми),
    `explicit` — его явно включённые, `conn` — подключение хода (для перепроверки набора перед вызовом), `model` —
    модель хода: локальной (`sections.is_local`) — меньше инструментов и короче описания."""

    async def search(self, query):
        return await execute(core.mcp_web_search(self, query))

    @staticmethod
    async def _list(session, timeout):
        """Каталог сервера (кэш `mcp_sources`) или слова отказа: недоступный сервер не рвёт ход."""
        return await execute(core.mcp_usable_catalog(session, timeout))

    async def discover(self, *, web=None, chat=None):
        """Каталоги серверов набора — из кэша (`mcp_sources.catalog`), без знакомства с сервером: его делает первый
        вызов. Холодный кэш: явные ждут каждый DISCOVER_SEC, серверы по умолчанию — все вместе
        `mcp_sources.DEFAULT_WAIT_SEC`; не успевший пропускается словами в `failed`. Отбор — группы доступа,
        выключенные в диалоге, «Интернет» (`_offered`; при флажке «Веб только через Cleaner» — только ходу через
        Cleaner, `cleaner_route.web_allowed`) и UPLOAD «с подтверждением» без явного включения; сверх
        предела запроса подключения (`profiles.max_tools`, без подключения — MAX_TOOLS) лишнее по порядку набора
        отбрасывается заметкой в `notes` (TRIMMED), ход не отказывает. Имя функции — `tool_name` (совпадения —
        с хвостом по порядку набора), описание — до DESCRIPTION_MAX знаков, локальной модели — LOCAL_DESCRIPTION_MAX.
        `web` — «Интернет» вместо прочитанного из диалога (`web_tools`)."""
        await execute(core.mcp_discover(self, chat, web))

    async def call(self, name, arguments, *, unified_search=False, confirmed_contract=None):
        """Вызов инструмента. Перед ним — заново: сервер в действующем наборе диалога, инструмент не выключен,
        открыт группами, веб-инструмент — при включённом «Интернете»; иначе шаг-ошибка без запроса к MCP.
        Подтверждение вызова спрашивает ход до него (`chat.StreamTask._calls`). Знакомство с сервером — здесь, при
        первом вызове."""
        return await execute(core.mcp_invoke(self, name, arguments, unified_search, confirmed_contract))

    async def close(self):
        await execute(core.mcp_close_sessions(self.sessions))
