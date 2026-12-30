"""«Проверить» подключение (спека 2026-10-21-studio-connection-check-design): паспорт адреса, ключа и
возможностей моделей.

- Пробы — только чтение (`GET`, `CHECK_TIMEOUT_SEC`): srvllm — `{base}/v1/models` и `{base}/slot/models`
  (slot-gate отвечает сам, карту не трогает); openai — `models_url`, ответил 200 — тот же запрос без
  ключа (открытый список — ключ `unverified`), у OpenRouter — ещё `{base}/key`. Ничего не генерирует, не
  освобождает карту и не читает `GET /slot/videos`. Сервер ходит только через `upstream` (список, имя,
  без перенаправлений).
- Каждый запрос — строка `routes` паспорта: адрес (`reach`), ключ (`key`: accepted, refused, limited,
  unverified, unknown), число моделей. Модели и возможности — capabilities.py; пробы прошлых проверок
  сохраняются, пока паспорт не обнулён (смена адреса, вида или токена — connections.patch).
- Подключение, убранное из списка (connections.dropped), — паспорт этими словами без запроса; прямое —
  409 `direct`: его проверяет браузер.
- Прямое подключение проверяет браузер и присылает итог `PUT …/passport`: сервер проверяет форму
  (пределы), ставит своё время, `source: browser` и сам выводит возможности.
- «Пробный ответ» (`POST …/probe`, браузером — полем `probes` того же PUT) — единственная тратящая проба:
  одно короткое сообщение отмеченной модели чата не-srvllm подключения, с параметрами профиля (profiles.py)
  без его предела ответа; отказ 400 с именем параметра — слова `profiles.REFUSED`.
- Подключение через Cleaner (`conn.routed`): всё — только через шлюз Cleaner, провайдеру мимо него запросов нет.
  Проверка — две строки паспорта: список моделей `GET /agent/openai/v1/models` (ключ провайдера и его адрес в
  заголовках) и самопроверка Cleaner `…/cleaner/check` (ключ, слои, провайдер); «Пробный ответ» — в своём контексте
  Cleaner подключения (`cleaner_route.context`, ресурс `probe`). Отказы Cleaner — его словами (`cleaner_route.words`).
- Журнал — только id и итог одним словом: ни адреса, ни моделей, ни слов сервиса.
"""
import logging
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

import capabilities
import cleaner_route
import clock
import connections
import model_options
import profiles
import sections
import upstream
from studio_native import core

CHECK_TIMEOUT_SEC = 10
PROBE_TIMEOUT_SEC = 60
PROBE_TEXT = "Ответь одним словом: ok"
PROBE_TOKENS = 16
MODELS_MAX = 500
ROUTES_MAX = 4
WORDS_MAX = 300

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/connections")


def _ms(start: float) -> int:
    return core.probe_millis(start, clock.NOW())


def _down(e: httpx.HTTPError, seconds: int = CHECK_TIMEOUT_SEC) -> str:
    return core.probe_down(isinstance(e, httpx.TimeoutException), isinstance(e, httpx.ConnectError),
                           type(e).__name__, seconds)


def refused_words(e: upstream.UpstreamRefused, conn) -> str:
    return core.provider_failure_message(e, conn, upstream, cleaner_route.unreachable)


#: 401 и 403 — своими словами, без текста сервиса: бывает, что он повторяет часть ключа
KEY_WORDS = {401: "не принят (401): введите токен заново", 403: "принят, маршрут закрыт (403)"}


def key_of(response: httpx.Response) -> dict:
    return core.provider_key_state(response, KEY_WORDS, WORDS_MAX, None)


UNVERIFIED = {"state": "unverified", "code": 200,
              "words": "сервис отдаёт список без ключа — ключ проверит первый запрос или «Пробный ответ»"}


def _model_rules():
    return capabilities.ID_MAX, connections.CONTEXT_FIELDS, capabilities.NAME_RULES, MODELS_MAX


def _urls(conn) -> list[str]:
    return core.provider_probe_urls(conn, connections.slot_url, connections.models_url, capabilities.profile)


def passport(conn, source: str, routes: list[dict], models: list[dict], probes: dict) -> dict:
    return core.passport_view(clock.NOW(), source, capabilities.profile(conn), routes, models, probes)


outcome = core.route_outcome


def found_of(conn, slot_ids: "list[str] | None", listed: "list[str] | None") -> dict:
    """Same discovery names as a refresh in the section editor."""
    return core.provider_sections(conn, slot_ids, listed, sections)


def _probes(snap: tuple) -> dict:
    """Пробы паспорта — читаются перед самой записью (после ожиданий): проба, кончившаяся во время
    проверки, не теряется."""
    return core.provider_previous_probes(snap, connections.passport_at)


async def check(conn) -> dict:
    """Проверка через сервер: `{"passport", "found"}`; паспорт сохраняется в подключении, если оно за время
    проверки не изменилось (снимок connections.snapshot), иначе 409 `changed`."""
    snap, report = core.provider_begin_check(conn)
    if report is not None:
        return report
    plan = core.ProviderInspection(conn, _urls, _model_rules())
    while target := plan.target():
        channel, path = target
        start = None if channel == "keyless" else clock.NOW()
        try:
            if channel == "cleaner":
                response = await cleaner_route.request(conn, "GET", path, timeout=CHECK_TIMEOUT_SEC)
            else:
                response = await upstream.request(conn, "GET", path, keyless=channel == "keyless",
                                                  timeout=CHECK_TIMEOUT_SEC)
        except (HTTPException, httpx.HTTPError, upstream.UpstreamRefused) as exc:
            core.provider_receive_route(plan, conn, start, None, exc)
        else:
            core.provider_receive_route(plan, conn, start, response, None)
    built, found = plan.report(conn, snap, (passport, _probes, found_of))
    return core.provider_publish_check(conn, snap, built, found)


def _changed() -> HTTPException:
    return HTTPException(409, {"code": "changed", "message": "подключение изменено, пока шла проверка — проверьте заново"})


# ---- пробный ответ -----------------------------------------------------------------

def _with_probes(conn, snap: tuple, source: str, fresh: dict) -> dict:
    """Пробы — в паспорт подключения (той же строки, что в снимке); паспорта нет — паспорт без проверки
    (`checked` None)."""
    return core.passport_probe(connections.passport_at(snap), source, capabilities.profile(conn), fresh)


def _refusal(r: httpx.Response) -> str:
    return core.provider_probe_refusal(r, KEY_WORDS, upstream.message)


async def probe(conn, model: str) -> dict:
    """`chat/completions` одним коротким сообщением — единственная тратящая проба, по отдельной кнопке.
    У srvllm её нет: роль local-gemma-abl заняла бы карту арендой, а release проверка не делает."""
    try:
        prepared = core.provider_start_test(
            conn, model, connections, (sections.is_local, cleaner_route.refuse_forced, core.provider_check_model),
            (profiles.request_params, model_options.api_id, clock.NOW), (PROBE_TEXT, PROBE_TOKENS))
    except ValueError as exc:
        code, message = exc.args
        raise HTTPException(409, {"code": code, "message": message}) from None
    if prepared is None:
        raise connections.refused(conn, upstream.UpstreamRefused("убран"))
    snap, params, body, start = prepared

    async def send(payload: dict) -> httpx.Response:
        if conn.routed:                                  # свой контекст Cleaner у подключения, провайдеру мимо — нет
            return await cleaner_route.request(conn, "POST", "/chat/completions", remote=remote, json=payload,
                                               timeout=PROBE_TIMEOUT_SEC)
        return await upstream.request(conn, "POST", connections.chat_url(conn), json=payload, timeout=PROBE_TIMEOUT_SEC)

    remote = None
    try:
        if conn.routed:
            remote = await cleaner_route.context(conn, "probe", str(conn.id))
        r = await send(body)
        retry = core.provider_retry_test(r, body, PROBE_TOKENS, upstream.json_body)
        if retry is not None:
            r = await send(retry)
    except (HTTPException, upstream.UpstreamRefused, httpx.HTTPError) as exc:
        result = core.provider_probe_failure(conn, exc)
    else:
        result = core.provider_probe_answer(r, conn, params, _ms(start), WORDS_MAX,
                                            (cleaner_route, profiles.refusal, _refusal))
    report = core.provider_finish_test(conn, snap, model, result, (clock.NOW, _with_probes, connections.save_passport), log)
    if report is None:
        raise _changed()
    return report


# ---- паспорт браузера --------------------------------------------------------------

Words = Annotated[str, Field(max_length=WORDS_MAX)]
ModelId = Annotated[str, Field(min_length=1, max_length=capabilities.ID_MAX)]
Modality = Annotated[str, Field(max_length=32)]


class ReachIn(BaseModel):
    ok: bool
    words: Words


class KeyIn(BaseModel):
    state: Literal["accepted", "refused", "limited", "unverified", "unknown"]
    code: int | None = Field(None, ge=100, le=599)
    words: Words


class RouteIn(BaseModel):
    path: str = Field(max_length=connections.URL_MAX)        # путь прямого адреса бывает длинным
    ms: int | None = Field(None, ge=0, le=3_600_000)
    status: int | None = Field(None, ge=100, le=599)
    count: int | None = Field(None, ge=0, le=1_000_000)
    reach: ReachIn
    key: KeyIn | None = None


class ArchIn(BaseModel):
    input_modalities: list[Modality] = Field(default_factory=list, max_length=16)
    output_modalities: list[Modality] = Field(default_factory=list, max_length=16)


class ModelIn(BaseModel):
    id: ModelId
    context_length: int | None = Field(None, ge=0)
    architecture: ArchIn | None = None


class ProbeIn(BaseModel):
    ok: bool
    ms: int | None = Field(None, ge=0, le=3_600_000)
    words: Words


class PassportIn(BaseModel):
    """Итог проверки браузером; время, источник и возможности ставит сервер."""
    routes: list[RouteIn] | None = Field(None, max_length=ROUTES_MAX)
    models: list[ModelIn] | None = Field(None, max_length=MODELS_MAX)
    probes: dict[ModelId, ProbeIn] | None = Field(None, max_length=16)


class ProbeBody(BaseModel):
    model: ModelId


def put_passport(conn, body: PassportIn) -> dict:
    """Проверка браузером — только у прямого подключения: подключение через сервер (или убранное из
    списка) браузер «проверенным» не сделает. Присланное — `source: browser`."""
    result, report = core.provider_submit_report(
        conn, body, connections, _model_rules(), (core.provider_check_model, clock.NOW, capabilities.profile, found_of))
    return core.provider_browser_result(conn, result, report)


def _uid(request: Request) -> int:
    return request.state.user.id


@router.post("/{conn_id}/check")
async def post_check(conn_id: int, request: Request):
    return await check(connections.get(_uid(request), conn_id, own=True))


@router.put("/{conn_id}/passport")
async def put_passport_route(conn_id: int, body: PassportIn, request: Request):
    return put_passport(connections.get(_uid(request), conn_id, own=True), body)


@router.post("/{conn_id}/probe")
async def post_probe(conn_id: int, body: ProbeBody, request: Request):
    return await probe(connections.get(_uid(request), conn_id, own=True), body.model)
