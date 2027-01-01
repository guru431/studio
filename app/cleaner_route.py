"""Шлюз Cleaner для внешних моделей (шаг схемы 66): настройки администратора и самопроверка.

- Адрес и служебный ключ зашифрованы в `settings[SETTINGS_KEY]`. Флажки обязательного Cleaner и веб-инструментов
  дополнительно хранятся открыто, чтобы пережить смену `STUDIO_DATA_KEY`. Если прежние флажки неизвестны,
  действуют оба ограничения. Панель просит заново ввести адрес и ключ (`reenter`).
- Сервер Studio ходит к Cleaner только по списку разрешённых адресов (`upstream`, сертификат — `STUDIO_CLEANER_CA`),
  ключ — только заголовком `X-Cleaner-Key`.
- Запросы пользователя (`context`, `stream`, `request`) идут через синтетическое подключение к самому Cleaner
  (`_gateway`): ключ провайдера — `Authorization`, адрес провайдера — `X-Cleaner-Upstream`, контекст — `X-Cleaner-Chat`,
  веб-инструменты — `X-Cleaner-Hold-Tools`. Не настроенный или недоступный Cleaner — отказ словами, обхода нет.
- Контекст — чат Cleaner на запись (`context`): строка `cleaner_contexts` со снимком адреса и служебного ключа,
  отмеченная `cleaner_route_contexts`. Смена адреса или ключа отправляет такие контексты в очередь удаления
  `cleaner_deletions` со снимком прежнего адреса и ключа и признаком `route` (триггер `cleaner_context_delete`):
  очередь удаляет их ключом в `X-Cleaner-Key`.
- Внутреннее и внешнее подключение — `is_external`; подключение через Cleaner — `routes` (переключатель
  `via_cleaner` или принудительный режим): такое подключение идёт через сервер (`Connection.routed`), а
  `upstream._prepare` не пускает его никуда, кроме адреса Cleaner.
- «Что получила модель» (`sent`): Studio хранит у ответа только id запроса Cleaner (`messages.cleaner_request`),
  текст с заменами просит у Cleaner служебным ключом.
- Журнал — только коды и числа: адресов и ключей в нём нет.
"""
import asyncio
import ipaddress
import logging
from collections.abc import Iterable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import httpx
from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from pydantic import BaseModel, Field

import security
import state
from studio_native import core, execute
import upstream

if TYPE_CHECKING:
    import connections

log = logging.getLogger("studio")
_replies = core.CleanerResponses(HTTPException, log, upstream)

SETTINGS_KEY = "cleaner_gateway"
POLICY_KEY = "cleaner_gateway_policy"
#: заголовок служебного ключа Cleaner
KEY_HEADER = "X-Cleaner-Key"
#: заголовки запроса к шлюзу: адрес провайдера (база), контекст (чат Cleaner), инструменты без восстановления
UPSTREAM_HEADER = "X-Cleaner-Upstream"
CHAT_HEADER = "X-Cleaner-Chat"
HOLD_HEADER = "X-Cleaner-Hold-Tools"
#: предел имён в `X-Cleaner-Hold-Tools` по контракту Cleaner; больше — отказ хода до запроса
HOLD_MAX = 128
HOLD_WORDS = "веб-инструментов хода больше, чем принимает Cleaner (128) — выключите часть MCP-серверов с пометкой «интернет»"
#: заголовок ответа шлюза: id запроса Cleaner («Что получила модель»)
REQUEST_HEADER = "x-cleaner-request"
#: маршруты шлюза Chat Completions; контексты — `/api/v1/chats`
AGENT_PATH = "/agent/openai/v1"
CHATS_PATH = "/api/v1/chats"
CONTEXT_TIMEOUT = httpx.Timeout(30, connect=10)
#: самопроверка шлюза: ключ, слои, доступность
CHECK_PATH = AGENT_PATH + "/cleaner/check"
CHECK_TIMEOUT = httpx.Timeout(30, connect=10)
URL_MAX = 2048

#: Перед откатом на код схемы 65 (столбца `via_cleaner` он не знает и отправил бы ход такого подключения провайдеру
#: напрямую), служба остановлена: ключ подключения через Cleaner сохраняется в `cleaner_rollback` и портится — прежний
#: код отвечает «токен не расшифрован». SQL не может проверить зашифрованный флажок принудительного режима, поэтому
#: при наличии настроек шлюза сохранению и блокировке подлежат все API-подключения. Повтор не затирает сохранённое.
ROLLBACK_66 = core.CLEANER_ROLLBACK_66

#: После возврата вперёд (выполняет `forward` при старте службы): ключи из `cleaner_rollback`. Ключ, введённый заново
#: прежним кодом, не затирается.
FORWARD_66 = core.CLEANER_FORWARD_66


forward = core.cleaner_recover_settings


class SettingsIn(BaseModel):
    base_url: str = Field(max_length=URL_MAX)
    key: str | None = Field(default=None, max_length=512)
    forced: bool = False
    web: bool | None = None   # нет поля (старая вкладка панели) — флажок прежний, пока есть адрес и ключ


#: предупреждение «настройки не расшифровываются» уже записано (до перезапуска службы)
_WARNED: list = []


_policy_value = core.cleaner_policy_value  # Также используется при восстановлении резервной копии.


# Флаги защиты продолжают действовать при потере ключа шифрования.
settings = core.cleaner_current_settings
public_settings = core.cleaner_visible_settings
configured = core.cleaner_configured
forced = core.cleaner_forced
web_only = core.cleaner_web_only


#: флажок `web_only`: «Интернет» и веб-инструменты MCP — только в диалогах через Cleaner (PATCH {web: true} — 409)
WEB_ONLY = "администратор разрешает «Интернет» и веб-инструменты MCP только в диалогах через Cleaner"


# Имя хоста, публичный IP и любой адрес вне списка считаются внешними.
web_allowed = core.cleaner_web_allowed
is_external = core.cleaner_external
is_external_url = core.cleaner_external_url
routes = core.cleaner_routes


#: принудительный режим: внешнее подключение в разделе, где Cleaner не работает (звук, картинки)
FORCED_SECTION = "администратор требует Cleaner для внешних моделей; этот раздел через Cleaner не работает"
#: принудительный режим: облачная роль шлюза srvllm в «Чате» и «Переводе» (Cleaner не ходит на частные адреса)
FORCED_SRVLLM = "администратор требует Cleaner; облачные роли srvllm через Cleaner пока не работают"
#: принудительный режим: шлюз s06 или srvllm не на частном адресе из списка — внешний, а через Cleaner идёт только `openai`
FORCED_GATEWAY = ("администратор требует Cleaner для внешних моделей; шлюз s06 или srvllm не на частном адресе"
                  " из списка через Cleaner не работает")


forced_refusal = core.cleaner_forced_refusal


#: диалог через Cleaner: «Прочитать», голосовой ввод и «Разговор» внешней моделью речи отдали бы ей восстановленный
#: текст или звук мимо Cleaner (спека 6.3: «в диалогах через Cleaner других путей нет»)
DIALOG_SPEECH = ("диалог идёт через Cleaner, а модель речи внешняя: текст или звук ушли бы мимо Cleaner —"
                 " выберите внутреннюю модель речи")


def chat_connection(user_id: int, chat_id: str) -> "int | None":
    """Подключение сохранённого диалога берётся с сервера и только для его владельца."""
    return core.cleaner_dialog_connection(user_id, chat_id)


dialog_routed = core.cleaner_dialog_routed
attachment_routed = core.cleaner_attachment_routed


def refuse_dialog_speech(user_id: int, dialog_conn_id: "int | None", conn: "connections.Connection", *,
                         routed: bool = False, chat_id: "str | None" = None) -> None:
    """Запретить внешнюю речь сохранённого диалога или черновика с Cleaner, либо ответа, полученного через Cleaner."""
    core.cleaner_require_speech(user_id, dialog_conn_id, conn, routed, chat_id)


OCR_PRIVATE = "для распознавания файла с Cleaner выберите внутреннюю модель «Сканов»"


refuse_ocr = core.cleaner_check_ocr
refuse_forced = core.cleaner_check_forced
save_settings = core.cleaner_write_settings


def _unset() -> HTTPException:
    return HTTPException(503, {"code": "cleaner_unset", "message": "Cleaner не настроен: нужны адрес и служебный ключ"})


async def check() -> dict:
    """Самопроверка шлюза Cleaner служебным ключом: `{ok, checks[]}`; недоступный Cleaner — 502 словами."""
    return await execute(core.cleaner_check_service())


# ---- запросы к шлюзу: контекст, ход, отказы словами ----------------------------------

UNSET = "Cleaner не настроен: данные не отправлены — обратитесь к администратору"
DOWN = "Cleaner недоступен: данные не отправлены"
UNLISTED = "адрес Cleaner убран из списка разрешённых: данные не отправлены"
CHANGED = "Диалог или настройки Cleaner изменились: отправьте запрос заново"
BAD_ID = "Cleaner вернул неверный идентификатор контекста"
#: 403 `client_role` (и 403 `/api/v1/chats`, где `code` нет): владелец служебного ключа лишился роли администратора
ROLE = ("Cleaner: владелец служебного ключа больше не администратор Cleaner — верните ему роль или выпустите"
        " служебный ключ у администратора Cleaner")
#: 401 служебному ключу (`/api/v1/chats` отвечает без `code`)
KEY_REFUSED = "Cleaner не принял служебный ключ — обратитесь к администратору"
#: ожидание контекста одной записи одним подключением: два хода не создают два чата Cleaner
LOCKS: dict[tuple, tuple[asyncio.Lock, int]] = {}


# Проверяем получателя и ключ перед каждым запросом к шлюзу.
_gateway = core.cleaner_gateway_connection
_config = core.cleaner_service_config
_headers = core.cleaner_gateway_headers


def headers(conn: "connections.Connection", remote: str, hold: Iterable[str] = ()) -> dict[str, str]:
    """Заголовки запроса к шлюзу по контракту Cleaner: служебный ключ — `X-Cleaner-Key`, ключ провайдера снимка
    задания — `Authorization` (`connections.token`: подключение сменили — ConnectionChanged до отправки), адрес
    провайдера, контекст и веб-инструменты, чьи аргументы Cleaner оставляет с заменами."""
    return _headers(_config(), conn, remote, hold)


_target = core.cleaner_service_target


@asynccontextmanager
async def stream(conn: "connections.Connection", path: str, *, remote: str, hold: Iterable[str] = (), **kw):
    """`POST` потоком в шлюз агентов Cleaner (`path` — `/chat/completions`); провайдер — только за Cleaner."""
    gateway, url, sent = _target(conn, path, remote, hold)
    async with upstream.stream(gateway, "POST", url, keyless=True, headers=sent, **kw) as response:
        yield response


async def request(conn: "connections.Connection", method: str, path: str, *, remote: "str | None" = None,
                  hold: Iterable[str] = (), **kw) -> httpx.Response:
    """Запрос в шлюз агентов Cleaner (`/models`, `/chat/completions` без потока); без `remote` — без контекста."""
    gateway, url, sent = _target(conn, path, remote, hold)
    return await upstream.request(gateway, method, url, keyless=True, headers=sent, **kw)


refusal = core.cleaner_response_refusal
words = core.cleaner_response_words
failure = core.cleaner_provider_failure
down = core.cleaner_request_failed
unreachable = core.cleaner_unreachable


async def models(conn: "connections.Connection") -> list[dict]:
    """Список моделей подключения через Cleaner: `GET /agent/openai/v1/models` с ключом провайдера и его адресом;
    результат — как `connections.fetch_models`. Отказы — 409 `refused` и 502 словами, провайдеру мимо Cleaner не идёт."""
    return await execute(core.cleaner_fetch_models(conn))


_owner = core.cleaner_context_owner


async def context(conn: "connections.Connection", resource: str, item_id: str) -> str:
    """id чата Cleaner записи (`resource` — `chat`, `translate` или `probe` — «Пробный ответ» подключения, запись — его id) для подключения через Cleaner. Строка
    `cleaner_contexts` хранит снимок адреса Cleaner и служебного ключа (шифром) и отмечена `cleaner_route_contexts`;
    повторно — та же, пока снимок совпадает с настройками. Иначе прежняя уходит в очередь удаления (триггер, со своим
    снимком), создаётся новая. Владелец — владелец записи: у общего подключения своей учётки нет."""
    return await execute(core.cleaner_load_context(LOCKS, (resource, item_id, conn.id), None))


#: «Что получила модель»: Cleaner больше не хранит запрос (журнал удалён за давностью, контекст удалён)
JOURNAL_GONE = "Cleaner уже не хранит этот запрос: журнал удалён"
SENT_PATH = AGENT_PATH + "/cleaner/chats/{chat}/requests/{request}"


#: пометка `messages.cleaner_request` ответа общего подключения: его системная часть (профиль администратора) учётке
#: не показывается — «текст и параметры профиля видит только администратор»
SHARED_MARK = "shared"


request_value = core.cleaner_request_value


async def sent(value: str, *, admin: bool = False) -> dict:
    """«Что получила модель» по id запроса Cleaner ответа (`messages.cleaner_request`, «<чат>/<запрос>[/shared]»):
    сообщения со стороны провайдера — с заменами, число инструментов, замены по типам. Только служебным ключом, без
    ключа и адреса провайдера. Ответ общего подключения не администратору — без системной части.
    Cleaner запроса не знает (404: журнал или контекст удалён) — 410 `journal_gone`."""
    return await execute(core.cleaner_sent_request(value, admin))


forget = core.cleaner_remove_context
