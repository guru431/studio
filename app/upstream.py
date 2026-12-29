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
import socket
import ssl
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx

import state
from studio_native import core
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


def refused_words(e: UpstreamRefused, conn) -> str:
    """Отказ до отправки — словами для пользователя; каждая причина — своими."""
    changed = isinstance(e, ConnectionChanged)
    return core.upstream_words(conn.name, e.reason, changed, changed and e.route, changed and e.deleted)


def parse_entry(text: str) -> str:
    """`host:port` в нижнем регистре; порт 1–65535 обязателен; иначе ValueError."""
    return core.endpoint_entry(text)


def allowlist() -> list[str]:
    return core.json_decode(core.service_setting(state.DB, "allowlist")["value"])


def _entry(url: httpx.URL) -> str | None:
    """Запись списка, к которой ведёт адрес, или None — адрес вне правил."""
    return core.endpoint_key(url, DEFAULT_PORTS)


def _parse(url) -> httpx.URL | None:
    return core.gateway_parse_url(url, httpx.URL, httpx.InvalidURL)


def named(url: httpx.URL) -> bool:
    """Хост адреса — имя, а не IP."""
    return core.endpoint_named(url.host)


def is_allowed(url) -> bool:
    return core.gateway_allowed(_parse(url), DEFAULT_PORTS, allowlist)


async def _resolve(host: str, port: int) -> list[str]:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise httpx.ConnectError("имя не разрешилось") from None
    return core.gateway_addresses(infos)


#: разрешение имени (хост, порт) → адреса; тесты подменяют
RESOLVE = _resolve

def _listed(conn, url) -> httpx.URL:
    return core.gateway_listed_url(conn, url, _parse, is_allowed, UpstreamRefused)


def _host_header(url: httpx.URL) -> str:
    return core.host_header(url, DEFAULT_PORTS)


async def _pinned(conn, url: httpx.URL) -> httpx.URL:
    """Адрес имени, проверенный сейчас: соединение идёт на него, SNI и `Host` — имя."""
    addresses = await RESOLVE(*core.gateway_resolve_target(url, DEFAULT_PORTS))
    return core.gateway_pin_url(conn, url, addresses, public_ip, UpstreamRefused)


def _cleaner_only(conn, url) -> None:
    """Предохранитель последней линии: подключение через Cleaner (`routed`) — только на адрес Cleaner из настроек
    (схема, хост, порт). Любой путь кода, что по ошибке понесёт ему адрес провайдера, получает отказ до ввода-вывода."""
    import cleaner_route                       # цикл: cleaner_route → connections → upstream
    core.gateway_cleaner_guard(conn, url, cleaner_route.settings, _parse, DEFAULT_PORTS, UpstreamRefused)


async def _prepare(conn, url, kw: dict, keyless: bool = False, auth: str | None = None) -> tuple[httpx.URL, dict]:
    import connections
    parsed, pin, kw = core.gateway_http_plan(conn, url, kw, keyless, auth, DEFAULT_PORTS,
                                             (_cleaner_only, _listed, connections.token))
    if pin:
        parsed = await _pinned(conn, parsed)
    return parsed, kw


def _client(conn) -> httpx.AsyncClient:
    """Клиент запроса: доверенный сертификат учётки — свой клиент, иначе Cleaner или общий."""
    return core.gateway_select_client(conn, state)


async def request(conn, method: str, url: str, *, keyless: bool = False, auth: str | None = None,
                  **kw) -> httpx.Response:
    """keyless — без заголовка `Authorization` (проверка: отдаёт ли сервис список без ключа); auth — готовое
    значение `Authorization` вызывающего (`connections.token` не зовётся); правила списка и имени — те же."""
    parsed, kw = await _prepare(conn, url, kw, keyless, auth)
    return await _client(conn).request(method, parsed, **kw)


@asynccontextmanager
async def stream(conn, method: str, url: str, *, keyless: bool = False, auth: str | None = None, **kw):
    parsed, kw = await _prepare(conn, url, kw, keyless, auth)
    async with _client(conn).stream(method, parsed, **kw) as response:
        yield response


# ---- доверенный сертификат и WebSocket ---------------------------------------

#: срок соединения и рукопожатия при получении сертификата, с
CERT_FETCH_SEC = 10


def pinned_context(pem: str) -> ssl.SSLContext:
    """Якорь доверия — ровно этот сертификат (системные корни не грузятся), без проверки имени: сертификат
    по IP часто без нужного SAN; частичная цепочка — сертификат сервера сам себе якорь. Без `VERIFY_X509_STRICT`:
    когда якорь — ровно этот сертификат, строгость RFC 5280 ничего не добавляет, а иной самоподписанный сертификат
    (`keyCertSign` без `CA:TRUE`) отвергался бы при совпавшем отпечатке."""
    return core.gateway_pinned_context(pem, ssl)


async def fetch_certificate(conn, url: str) -> bytes:
    """DER сертификата https-сервера рукопожатием без проверки — показать отпечаток владельцу. Адрес — по тем
    же правилам списка и имени (отказ до всякого ввода-вывода); данные по соединению не идут."""
    parsed, name, _ = core.gateway_socket_plan(conn, url, True, (_cleaner_only, _listed, named, _host_header))
    if name:
        parsed = await _pinned(conn, parsed)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    _, writer = await asyncio.wait_for(
        asyncio.open_connection(parsed.host, parsed.port or 443, ssl=context, server_hostname=name),
        CERT_FETCH_SEC)
    try:
        return writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
    finally:
        writer.close()


@dataclass(frozen=True)
class WsTarget:
    """Куда соединяться WebSocket: проверенный IP, SNI-имя и `Host` — имя адреса (для IP-записи SNI нет)."""
    host: str
    port: int
    path: str
    ssl: ssl.SSLContext | None
    server_hostname: str | None
    host_header: str


async def ws_target(conn, url: str) -> WsTarget:
    """Цель `ws://`/`wss://` для `http://`/`https://` адреса — по тем же правилам списка и имени, что у
    запросов; `wss` — с доверенным сертификатом учётки или системными корнями."""
    parsed, name, host_header = core.gateway_socket_plan(conn, url, False, (_cleaner_only, _listed, named, _host_header))
    if name:
        parsed = await _pinned(conn, parsed)
    return core.gateway_ws_target(conn, parsed, name, host_header, DEFAULT_PORTS,
                                  (pinned_context, ssl.create_default_context, WsTarget))


# ---- отказы шлюза ------------------------------------------------------------

def json_body(response: httpx.Response) -> dict:
    return core.gateway_response_object(response)


def message(response: httpx.Response, *, body: dict | None = None) -> str | None:
    """Сообщение отказа шлюза: OpenAI `error.message`, LiteLLM `detail` или None."""
    return core.gateway_message(json_body(response) if body is None else body)


def deployment_failure(response: httpx.Response) -> bool:
    """Distinguish an explicit backend failure from the slot gate's retryable 503."""
    return core.deployment_failure(json_body(response))


#: где правят ключ подключения (раздела «Профиль» больше нет)
KEY_PLACE = "«Настройки» → раздел → «⋯» у подключения → «Изменить»"
DEPLOYMENT_DOWN = "служба модели временно недоступна"


def gateway_error(response: httpx.Response, conn) -> str:
    """Отказ сервиса словами. Шлюз студии (srvllm, s06) — словами шлюза и карты; облако и прочие
    OpenAI-совместимые (и Cleaner) — «сервис «имя» …»: карты у них нет."""
    return core.gateway_response_words(response, conn, KEY_PLACE, DEPLOYMENT_DOWN)
