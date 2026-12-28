"""Подключения профиля (спека, раздел 7.9): OpenAI-совместимые и шлюз srvllm.

- Токен хранится зашифрованным (security.encrypt); наружу — только `token_hint`.
- `proxied` — адрес в списке администратора (upstream.is_allowed): такие подключения сервер
  зовёт сам, их токен браузеру не отдаётся никогда. Прочие (прямые) браузер зовёт сам: им
  нужен https (кроме localhost) — токен прямого подключения отдаётся только его владельцу.
- `server_only` в базе липкий: ставится, когда токен сохранён при адресе через сервер, и
  снимается, только когда новый токен сохранён при прямом. Пока он стоит, `/token` — отказ,
  даже если адрес потом убрали из списка.
- Смена вида, схемы, хоста, порта или пути адреса (или того, идёт ли подключение через сервер) —
  только с новым токеном: иначе ключ шлюза ушёл бы на другой адрес или в браузер. Снимок
  подключения у задания после такой смены (и после удаления) ключа не получает — token().
- `via_cleaner` — переключатель «Через Cleaner» (только внешние `openai`, разделы чат и перевод); `routed` — ход
  идёт через Cleaner (`cleaner_route.routes`: переключатель или принудительный режим). Такое подключение всегда
  `proxied` (сервер зовёт только Cleaner, провайдера проверяет Cleaner), его токен браузеру не отдаётся. Смена
  переключателя обнуляет паспорт и нового токена не требует.
- Через сервер путь IP-адреса фиксирован: srvllm — без пути, openai — без пути или `/v1`; у имени
  из списка (публичный https-хост) путь любой.
- srvllm — всегда через сервер: вне списка такое подключение не сохраняется.
- Разделы подключения — его связи в `section_links` (sections.py); поле `sections` POST и PATCH
  ставит связи ровно на эти разделы. Виды по разделам — KINDS.
- `dropped` — адрес убрали из списка, а подключение прямым не стало (srvllm, `server_only`, адрес без
  https): «Обновить модели» и «Проверить» говорят «убран из списка администратора», а не «нет связи».
  PATCH проверяет адрес (check_base_url), только если меняются вид или адрес: такое подключение можно
  переименовать и убрать из разделов, а новый раздел, кроме чата, ему — отказ `server`.
- Паспорт (`passport`, checks.py) — итог «Проверить» JSON; смена адреса, вида или токена его обнуляет;
  `out(…, passport=False)` — зеркала панели администратора.
- Профиль (profiles.py): `out` отдаёт подсказки (и у общих), `profile_set` — только у своих.
- Журнал — только id: имена, адреса и токены туда не пишутся.
"""
import logging
from dataclasses import dataclass, field, replace

import httpx
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator

import access
import cleaner_route
import clock
import chat_sampling
import security
import state
import upstream
from studio_native import core

KINDS = {"openai": {"chat", "photo", "transcribe", "translate", "speech", "dictation"},
         "srvllm": {"chat", "photo", "video", "transcribe", "ocr", "translate", "speech", "dictation"}}
NATIVE_SECTIONS = {"chat", "translate", "transcribe", "ocr", "dictation"}
NAME_MAX = 64
URL_MAX = 2048
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}   # их браузер считает безопасными и без https
PROXIED_PATHS = {"srvllm": {"/"}, "openai": {"/", "/v1"}}   # httpx.URL: пустой путь — «/»

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/connections")


@dataclass(frozen=True)
class Connection:
    id: int
    user_id: int | None
    name: str
    kind: str
    base_url: str
    sections: frozenset[str]
    proxied: bool
    server_only: bool = False
    cleaner: bool = False
    s06: bool = False
    shared: bool = False
    via_cleaner: bool = False
    routed: bool = False
    model_options: dict = field(default_factory=dict, repr=False)
    local_models: bool = False

    @property
    def owner_id(self) -> int | None:
        return None if self.shared else self.user_id


def _few_sections(wanted: list[str] | None) -> list[str] | None:
    # Модуль разделов использует Connection. Его реестр нужен только при работе с данными.
    import sections

    if wanted is not None and len(wanted) > len(sections.SECTIONS):
        raise ValueError("разделов больше, чем их есть")
    return wanted


class ConnIn(BaseModel):
    name: str = Field(max_length=NAME_MAX)
    kind: str = Field(max_length=16)
    base_url: str = Field(max_length=URL_MAX)
    token: str = Field(max_length=4096)
    cleaner: bool = False
    s06: bool = False
    via_cleaner: bool = False
    local_models: bool = False
    sections: list[str] = Field(default_factory=list)
    _few = field_validator("sections")(classmethod(lambda cls, v: _few_sections(v)))


class ConnPatch(BaseModel):
    name: str | None = Field(None, max_length=NAME_MAX)
    kind: str | None = Field(None, max_length=16)
    base_url: str | None = Field(None, max_length=URL_MAX)
    token: str | None = Field(None, max_length=4096)
    cleaner: bool | None = None
    s06: bool | None = None
    via_cleaner: bool | None = None
    local_models: bool | None = None
    sections: list[str] | None = None
    _few = field_validator("sections")(classmethod(lambda cls, v: _few_sections(v)))


def _gone() -> HTTPException:
    return HTTPException(404, {"code": "gone", "message": "такого подключения нет"})


def admin_controls(user_id: int | None) -> bool:
    return user_id is None or core.provider_admin(state.DB, user_id)


def _from_row(row, user_id: int | None) -> Connection:
    import sections

    conn = core.connection_record(row, user_id, sections.SECTIONS, upstream.is_allowed(row["base_url"]), Connection)
    # подключение через Cleaner — всегда через сервер, даже если адреса провайдера нет в списке
    return replace(conn, routed=True, proxied=True) if cleaner_route.routes(conn) else conn


_COLS = ("id, user_id, name, kind, base_url, server_only, cleaner, s06, via_cleaner, model_options, local_models,"
         " (SELECT json_group_array(l.section) FROM section_links l WHERE l.connection_id = connections.id) AS linked")


def _gate(user_id: int | None, gate: bool) -> tuple[str, tuple]:
    """Общее подключение, закрытое учётке группами доступа (access.py), — как отсутствующее. Без фильтра
    (`gate=False`) — только фоновые пути работы, принятой до смены правил (снимок задания, release карты)."""
    if user_id is None or not gate:
        return "", ()
    clause, args = access.shared_filter(user_id, "connection", "connections.id")
    return f" AND {clause}", args


def list_for(user_id: int | None, *, gate: bool = True) -> list[Connection]:
    return core.provider_list(state.DB, _COLS, user_id, _gate(user_id, gate), _from_row)


def get(user_id: int | None, conn_id: int, *, own: bool = False, gate: bool = True) -> Connection:
    conn = core.provider_get(state.DB, _COLS, user_id, conn_id, own, _gate(user_id, gate), _from_row)
    if conn is None:
        raise _gone()
    return conn


def model_endpoint(conn: Connection) -> tuple:
    """Параметры получателя запросов. Имя карточки и список разделов модель не меняют."""
    return core.connection_recipient(conn, None)


def chat_recipient(conn: Connection, model: str) -> tuple:
    """Remapping an alias changes the recipient of a transcript."""
    return core.connection_recipient(conn, model)


def current_model_endpoint(conn: Connection) -> bool:
    """Снимок всё ещё на месте после ожидания ответа шлюза."""
    try:
        return model_endpoint(get(conn.user_id, conn.id, gate=False)) == model_endpoint(conn)
    except HTTPException:
        return False


def token(conn: Connection, *, route: bool = True) -> str:
    """Токен — только той строке, что в снимке `conn`: задание держит снимок, а ключ читается свежим.
    Строку удалили (или id занят чужой) — ConnectionChanged(deleted); сменились вид или адрес —
    ConnectionChanged: новый ключ не уходит прежнему адресу. Новый ключ тому же адресу — можно. Маршрут через
    Cleaner (`cleaner_route.routes`) сейчас не тот, что в снимке (`routed`), или флажок администратора включён, а
    подключение внешнее и не через Cleaner (внешний шлюз s06 или srvllm), — ConnectionChanged(route): работа,
    начатая до флажка, дальше не идёт. `route=False` — только подсказка ключа карточки (`out`), запроса нет."""
    changed, encrypted = core.provider_key(
        state.DB, conn, _address, route, cleaner_route.routes, cleaner_route.forced, cleaner_route.is_external,
    )
    if changed:
        raise upstream.ConnectionChanged(conn, deleted=changed == "deleted", route=changed == "route")
    try:
        return security.decrypt(encrypted)
    except InvalidToken:
        raise upstream.UpstreamRefused(f"подключение {conn.id}: токен не расшифрован", "token") from None


def _api(conn: Connection) -> str:
    return core.api_root(conn)


def chat_url(conn: Connection) -> str:
    return _api(conn) + "/chat/completions"


def models_url(conn: Connection) -> str:
    return _api(conn) + "/models"


#: поля предела контекста в записи `GET …/models` по порядку: OpenRouter и подобные, vLLM, LiteLLM
CONTEXT_FIELDS = ("context_length", "max_model_len", "max_input_tokens")


def context_size(raw: dict) -> int | None:
    """Предел контекста модели из записи списка моделей: первое из CONTEXT_FIELDS — целое больше нуля."""
    return core.context_size(raw, CONTEXT_FIELDS)


def slot_url(conn: Connection, path: str) -> str:
    return f"{conn.base_url}/slot{path}"


def _direct_ok(base_url: str) -> bool:
    """Прямое подключение браузер откроет: https или петля."""
    url = httpx.URL(base_url)
    return url.scheme == "https" or url.host in LOCAL_HOSTS


def dropped(conn: Connection) -> bool:
    """Не через сервер, но и не прямое: адрес убрали из списка, а токен вводили для сервера (или это
    srvllm, или адрес без https) — браузеру его не выдать, серверу туда нельзя."""
    return not conn.proxied and (conn.server_only or conn.kind == "srvllm" or conn.s06 or not _direct_ok(conn.base_url))


def passport_of(conn: Connection) -> dict | None:
    return core.provider_passport(state.DB, conn.id, conn.owner_id)


def snapshot(conn: Connection) -> tuple:
    """Снимок для паспорта: проверка ждёт ответа до десятков секунд, а за это время токен могли сменить
    (паспорт обнулён), подключение — удалить, а его id — отдать новому подключению другого пользователя."""
    return core.provider_snapshot(state.DB, conn)


def passport_at(snap: tuple) -> dict | None:
    """Паспорт строки, если она всё ещё та, что в снимке; иначе None."""
    return core.provider_passport_at(state.DB, snap)


def save_passport(snap: tuple, passport: dict) -> bool:
    """Записать паспорт только той же строке, что в снимке; False — подключение изменили или удалили."""
    return core.provider_set_passport(state.DB, snap, passport)


def out(conn: Connection, passport: bool = True) -> dict:
    """passport=False — зеркала панели администратора: паспорт чужого подключения туда не идёт."""
    import sections

    import profiles

    return core.provider_card(
        conn, passport, (sections.SECTIONS, sections.accepts, dropped, token, upstream.UpstreamRefused),
        (profiles.is_set, admin_controls, profiles.suggestions_of, profiles.effort_ok, passport_of),
        (cleaner_route.is_external, cleaner_route.forced, cleaner_route.configured),
    )


# ---- проверка при сохранении ---------------------------------------------------

def _bad(code: str, message: str, status: int = 422) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def check_name(text: str) -> str:
    name = text.strip()
    if not name:
        raise _bad("name", "нужно имя подключения")
    return name


def check_token(text: str) -> str:
    secret = core.connection_secret(text)
    if secret is None:
        raise _bad("token", "токен — 1–512 печатных знаков ASCII")
    return secret


def check_base_url(kind: str, text: str) -> str:
    """Адрес без хвостового `/`; отказ 422, если подключение такого вида туда нельзя."""
    raw = text.strip().rstrip("/")
    url = upstream._parse(raw)
    if issue := core.endpoint_problem(raw, url, upstream.DEFAULT_PORTS, False):
        raise _bad(*issue)
    listed = upstream.is_allowed(raw)
    if issue := core.provider_problem(kind, url, listed, listed and upstream.named(url), PROXIED_PATHS, LOCAL_HOSTS):
        raise _bad(*issue)
    return raw


def check_sections(kind: str, wanted: list[str], s06: bool = False) -> list[str]:
    import sections

    if kind not in KINDS:
        raise _bad("kind", "вид подключения — openai или srvllm")
    supported = NATIVE_SECTIONS if s06 else KINDS[kind]
    try:
        return core.connection_sections(wanted, supported, sections.SECTIONS)
    except ValueError as exc:
        raise _bad("sections", str(exc)) from None


# ---- общие действия (профиль и панель администратора) ------------------------

def _check_shared(user_id: int | None, base_url: str, cleaner: bool) -> None:
    if user_id is None and (cleaner or not upstream.is_allowed(base_url)):
        raise _bad("server", "общий API моделей — через сервер по адресу из списка разрешённых, кроме Cleaner")


def _checks():
    return check_name, check_token, check_sections, check_base_url, admin_controls, _bad


def _routes():
    return _check_shared, _check_s06, _check_cleaner, _check_via_cleaner


def create(user_id: int | None, body: ConnIn) -> dict:
    import sections

    name, secret, base_url, wanted = core.provider_new(user_id, body, _checks(), _routes())
    with state.transaction():               # подключение — вместе со связями или никак
        fields = name, base_url, security.encrypt(secret), upstream.is_allowed(base_url)
        cid = core.provider_insert(state.DB, user_id, body, fields, clock.NOW(), wanted, sections.set_sections)
    log.info("владелец %s: подключение %d создано", user_id, cid)
    return out(get(user_id, cid))


def _address(base_url: str) -> tuple:
    """Куда на самом деле идёт запрос: схема, хост, порт (с умолчанием) и путь."""
    url = httpx.URL(base_url)
    return url.scheme, url.host, url.port or upstream.DEFAULT_PORTS.get(url.scheme), url.path


def _check_cleaner(kind: str, base_url: str, wanted: list[str]) -> None:
    import sections

    if issue := core.gateway_problem(kind, True, False, upstream.is_allowed(base_url), httpx.URL(base_url).path,
                                     bool(set(wanted) - set(sections.CLEANER))):
        raise _bad(*issue)


def _check_via_cleaner(kind: str, base_url: str, cleaner: bool, s06: bool, wanted: list[str]) -> None:
    """Переключатель «Через Cleaner»: только внешнее подключение вида openai и только чат и перевод."""
    import sections

    external = kind == "openai" and not cleaner and not s06 and cleaner_route.is_external_url(base_url)
    if issue := core.via_problem(kind, cleaner, s06, external, bool(set(wanted) - set(sections.CLEANER))):
        raise _bad(*issue)


def _check_s06(kind: str, base_url: str, cleaner: bool) -> None:
    if issue := core.gateway_problem(kind, cleaner, True, upstream.is_allowed(base_url), httpx.URL(base_url).path, False):
        raise _bad(*issue)


def patch(user_id: int | None, conn_id: int, body: ConnPatch) -> dict:
    import sections

    conn = get(user_id, conn_id, own=True)
    changes, chosen, reset_facts = core.provider_patch(
        conn, body, _checks(), _routes(), sections.SERVER_ONLY, Connection,
        (upstream.is_allowed, cleaner_route, _address, lambda token: security.encrypt(check_token(token))),
    )
    with state.transaction():
        core.provider_update(state.DB, user_id, conn_id, changes, chosen, reset_facts, sections.set_sections)
    log.info("владелец %s: подключение %d изменено", user_id, conn_id)
    return out(get(user_id, conn_id))


def delete(user_id: int | None, conn_id: int) -> None:
    import sections

    get(user_id, conn_id, own=True)
    with state.transaction():               # связи и умолчания — каскадом, затем порядок в разделах
        core.provider_remove(state.DB, user_id, conn_id, sections.settle_all)
    log.info("владелец %s: подключение %d удалено", user_id, conn_id)


# ---- API профиля -------------------------------------------------------------

def _uid(request: Request) -> int:
    return request.state.user.id


@router.get("")
async def list_connections(request: Request):
    return {"items": [out(c) for c in list_for(_uid(request))]}


@router.post("", status_code=201)
async def create_connection(body: ConnIn, request: Request):
    return create(_uid(request), body)


@router.patch("/{conn_id}")
async def patch_connection(conn_id: int, body: ConnPatch, request: Request):
    return patch(_uid(request), conn_id, body)


@router.delete("/{conn_id}", status_code=204)
async def delete_connection(conn_id: int, request: Request):
    delete(_uid(request), conn_id)
    return Response(status_code=204)


def refused(conn: Connection, e: upstream.UpstreamRefused) -> HTTPException:
    return HTTPException(409, {"code": "refused", "message": upstream.refused_words(e, conn)})


def check_reachable(conn: Connection) -> None:
    """Подключение, убранное из списка, — 409 `refused` этими словами; прямое — 409 `direct`."""
    if dropped(conn):
        raise refused(conn, upstream.UpstreamRefused(f"подключение {conn.id}: адрес не из списка администратора"))
    if not conn.proxied:
        raise HTTPException(409, {"code": "direct", "message": "список моделей прямого подключения берёт браузер"})


async def fetch_models(conn: Connection, *, slot: bool = False) -> list[dict]:
    """Модели подключения через сервер (`GET …/models`): `{"id"[, "context_length"]}` (предел — `context_size`); прямое — 409,
    его список берёт браузер; адрес убран из списка (или имя ведёт внутрь) — 409 `refused` словами;
    нет связи или отказ сервиса — 502 словами."""
    check_reachable(conn)
    if conn.routed:                                  # через Cleaner: провайдеру мимо него не ходим
        return await cleaner_route.models(conn)
    try:
        url = slot_url(conn, "/models") if slot else models_url(conn)
        r = await upstream.request(conn, "GET", url)
    except upstream.UpstreamRefused as e:
        raise refused(conn, e) from None
    except httpx.HTTPError:
        raise HTTPException(502, {"code": "upstream", "message": f"нет связи с подключением «{conn.name}»"}) from None
    if not r.is_success:
        raise HTTPException(502, {"code": "upstream", "message": upstream.gateway_error(r, conn)})
    data = upstream.json_body(r).get("data")
    return await catalogue_items(conn, data) if not slot else model_items(data)


def model_items(data) -> list[dict]:
    """Записи `data` списка моделей — `{"id"[, "context_length"]}`; прочее пропускается."""
    return core.model_items(data, CONTEXT_FIELDS, chat_sampling.catalogue)


async def gateway_model_parameters(conn: Connection, model: str) -> dict:
    if conn.kind != "srvllm" and not conn.s06:
        return {}
    try:
        response = await upstream.request(conn, "GET", conn.base_url.rstrip("/") + "/model_group/info", timeout=3)
    except (httpx.HTTPError, upstream.UpstreamRefused):
        return {}
    rows = upstream.json_body(response).get("data") if response.is_success else None
    return core.gateway_parameters(rows, model, chat_sampling.catalogue)


async def catalogue_items(conn: Connection, data) -> list[dict]:
    """Resolve the s06 rotation aliases without adding models outside the caller's catalogue."""
    items = model_items(data)
    if not conn.s06 or not items:
        return items
    try:
        response = await upstream.request(conn, "GET", conn.base_url.rstrip("/") + "/limits", timeout=5)
    except (httpx.HTTPError, upstream.UpstreamRefused):
        return items
    services = upstream.json_body(response).get("services") if response.is_success else None
    return core.resolve_aliases(items, services, chat_sampling.catalogue)


@router.get("/{conn_id}/models")
async def models(conn_id: int, request: Request):
    return {"items": await fetch_models(get(_uid(request), conn_id, own=True))}


@router.get("/{conn_id}/token")
async def get_token(conn_id: int, request: Request):
    conn = get(_uid(request), conn_id)
    # server_only, srvllm и адрес, который браузер сам не откроет, — тоже отказ: такое подключение
    # было через сервер, пока адрес не убрали из списка, и его токен браузеру не предназначался
    if conn.shared or conn.server_only or conn.proxied or conn.kind == "srvllm" or conn.s06 or not _direct_ok(conn.base_url):
        raise HTTPException(403, {"code": "proxied", "message": "токен подключения через сервер не выдаётся"})
    # адреса — вместе с токеном: браузер несёт его только туда, а не по списку, который мог устареть
    try:
        secret = token(conn)
    except upstream.UpstreamRefused as e:
        raise refused(conn, e) from None
    return {"token": secret, "chat_url": chat_url(conn), "models_url": models_url(conn)}
