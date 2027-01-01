"""Запросы сервера наружу — только по списку администратора `host:port` (граница SSRF).

Сервер ходит к хосту подключения, только если хост и порт адреса ТОЧНО совпадают с записью
списка (`settings.allowlist`): без userinfo, только http/https, порт по умолчанию 80/443.
Запись — IP (`10.0.0.5:4000`, `[::1]:8080`) или имя (`api.openai.com:443`). Имя — только для
https: при каждом запросе сервер разрешает его сам (`RESOLVE`), отказывает, если хоть один адрес
не публичный (`ipaddress.is_global`: частные, петля, link-local, CGNAT, multicast,
зарезервированные), и соединяется именно с проверенным адресом (SNI и `Host` — имя): подмена DNS
между проверкой и запросом ничего не даёт. Внутренние адреса — только IP-записями.
Переадресации не выполняются — ответ 3xx возвращается как есть, второго запроса нет.
Ключ — только адресу своего снимка подключения: подключение, удалённое или сменившее вид или
адрес после снимка, — ConnectionChanged до отправки (connections.token).
Проверка — до всякого ввода-вывода; адрес разбирает тот же httpx.URL, по которому идёт запрос.
Вызывающий без строки подключения (учётка Open WebUI) передаёт свой `Authorization` (`auth`) и доверенный
сертификат (`cert_pem` → `pinned_context`); WebSocket и получение сертификата — по тем же правилам (`ws_target`,
`fetch_certificate`).
"""
import asyncio
import ssl
from contextlib import asynccontextmanager

import httpx

import state
from studio_native import core, execute
from public_address import public_ip

DEFAULT_PORTS = {"http": 80, "https": 443}


class UpstreamRefused(Exception):
    """Запрос не отправлен. `reason`: `unlisted` — адреса нет в списке администратора, `internal` — имя из
    списка разрешается во внутренний адрес, `changed` — подключение сменили после снимка, `cleaner` — подключение
    через Cleaner просит адрес не Cleaner: текст пользователя провайдеру мимо Cleaner не уходит."""

    def __init__(self, message: str, reason: str = "unlisted"):
        super().__init__(message)
        self.reason = reason


class ConnectionChanged(UpstreamRefused):
    """Подключение удалили или сменили его вид или адрес после того, как задание взяло снимок:
    ключ не отдан (connections.token) — новый ключ ушёл бы прежнему адресу."""

    def __init__(self, conn, deleted: bool, route: bool = False):
        super().__init__(f"подключение {conn.id}: {'удалено' if deleted else 'изменено'}", "changed")
        self.deleted = deleted
        #: сменился маршрут через Cleaner (переключатель или флажок администратора) после снимка
        self.route = route


refused_words = core.upstream_refused_words


# `host:port` в нижнем регистре; порт 1–65535 обязателен; иначе ValueError.
parse_entry = core.endpoint_entry


allowlist = core.upstream_allowlist
_entry = core.upstream_entry
_parse = core.upstream_parse
named = core.upstream_named
is_allowed = core.upstream_allowed


async def _resolve(host: str, port: int) -> list[str]:
    return await execute(core.gateway_resolve(host, port))


#: разрешение имени (хост, порт) → адреса; тесты подменяют
RESOLVE = _resolve

_listed = core.upstream_listed
_host_header = core.upstream_host_header
# Для routed разрешены только схема, хост и порт Cleaner из настроек.
_cleaner_only = core.upstream_cleaner_only


async def _prepare(conn, url, kw: dict, keyless: bool = False, auth: str | None = None) -> tuple[httpx.URL, dict]:
    return await execute(core.upstream_prepare(conn, url, kw, keyless, auth))


_client = core.upstream_client


async def request(conn, method: str, url: str, *, keyless: bool = False, auth: str | None = None,
                  **kw) -> httpx.Response:
    """keyless — без заголовка `Authorization` (проверка: отдаёт ли сервис список без ключа); auth — готовое
    значение `Authorization` вызывающего (`connections.token` не зовётся); правила списка и имени — те же."""
    return await execute(core.upstream_dispatch(conn, method, url, kw, keyless, auth, False))


@asynccontextmanager
async def stream(conn, method: str, url: str, *, keyless: bool = False, auth: str | None = None, **kw):
    context = await execute(core.upstream_dispatch(conn, method, url, kw, keyless, auth, True))
    async with context as response:
        yield response


# ---- доверенный сертификат и WebSocket ---------------------------------------

#: срок соединения и рукопожатия при получении сертификата, с
CERT_FETCH_SEC = 10


# Доверяем ровно указанному сертификату, без системных корней.
pinned_context = core.upstream_pinned_context


async def fetch_certificate(conn, url: str) -> bytes:
    """DER сертификата https-сервера рукопожатием без проверки — показать отпечаток владельцу. Адрес — по тем
    же правилам списка и имени (отказ до всякого ввода-вывода); данные по соединению не идут."""
    return await execute(core.upstream_socket(conn, url, True))


WsTarget = core.WsTarget


async def ws_target(conn, url: str) -> WsTarget:
    """Цель `ws://`/`wss://` для `http://`/`https://` адреса — по тем же правилам списка и имени, что у
    запросов; `wss` — с доверенным сертификатом учётки или системными корнями."""
    return await execute(core.upstream_socket(conn, url, False))


# ---- отказы шлюза ------------------------------------------------------------

json_body = core.gateway_response_object


message = core.upstream_message
deployment_failure = core.upstream_deployment_failure


#: где правят ключ подключения (раздела «Профиль» больше нет)
KEY_PLACE = "«Настройки» → раздел → «⋯» у подключения → «Изменить»"
DEPLOYMENT_DOWN = "служба модели временно недоступна"


gateway_error = core.upstream_error
