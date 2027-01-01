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
from studio_native import core, execute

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


_few_sections = core.connection_section_count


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


# Для фоновой работы по уже принятому заданию list_for/get допускают gate=False.
# В обычном запросе общее подключение, закрытое группами, выглядит отсутствующим.
_COLS = core.PROVIDER_COLUMNS
admin_controls = core.connection_admin_controls
_from_row = core.connection_from_row
_gate = core.connection_gate
list_for = core.connection_list
get = core.connection_get
model_endpoint = core.connection_model_endpoint
chat_recipient = core.connection_recipient
current_model_endpoint = core.connection_still_current

# Свежий ключ выдаётся только получателю сохранённого снимка.
# route=False используется для подсказки на карточке без отправки запроса.
token = core.connection_current_token
_api = core.api_root
chat_url = core.connection_chat_url
models_url = core.connection_models_url

#: поля предела контекста в записи `GET …/models` по порядку: OpenRouter и подобные, vLLM, LiteLLM
CONTEXT_FIELDS = ("context_length", "max_model_len", "max_input_tokens")


context_size = core.connection_context_size
slot_url = core.connection_slot_url
_direct_ok = core.connection_direct_ok
dropped = core.connection_dropped
passport_of = core.connection_passport
snapshot = core.connection_passport_snapshot
passport_at = core.connection_passport_at
save_passport = core.connection_save_passport
out = core.connection_card


# ---- проверка при сохранении ---------------------------------------------------

def _bad(code: str, message: str, status: int = 422) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


_rules = core.ProviderRules(upstream, httpx.URL, cleaner_route, _bad)
check_name = _rules.name
check_token = _rules.token
_check_cleaner = _rules.personal


check_base_url = core.connection_validate_url
check_sections = core.connection_validate_sections
create = core.connection_create
_address = core.connection_address
patch = core.connection_update
delete = core.connection_delete


# ---- API профиля -------------------------------------------------------------

def _uid(request: Request) -> int:
    return request.state.user.id


@router.get("")
async def list_connections(request: Request):
    return core.connection_cards(_uid(request))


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


check_reachable = core.connection_require_access


async def fetch_models(conn: Connection, *, slot: bool = False) -> list[dict]:
    """Модели подключения через сервер (`GET …/models`): `{"id"[, "context_length"]}` (предел — `context_size`); прямое — 409,
    его список берёт браузер; адрес убран из списка (или имя ведёт внутрь) — 409 `refused` словами;
    нет связи или отказ сервиса — 502 словами."""
    return await execute(core.provider_fetch_models(conn, slot))


model_items = core.connection_model_items


async def _metadata(conn: Connection, model: str | None, items: list[dict] | None, timeout: int):
    return await execute(core.provider_read_metadata(conn, model, items, timeout))


async def gateway_model_parameters(conn: Connection, model: str) -> dict:
    return await _metadata(conn, model, None, 3)


async def catalogue_items(conn: Connection, data) -> list[dict]:
    """Resolve the s06 rotation aliases without adding models outside the caller's catalogue."""
    return await _metadata(conn, None, model_items(data), 5)


@router.get("/{conn_id}/models")
async def models(conn_id: int, request: Request):
    return {"items": await fetch_models(get(_uid(request), conn_id, own=True))}


@router.get("/{conn_id}/token")
async def get_token(conn_id: int, request: Request):
    return core.connection_browser_token(_uid(request), conn_id)
