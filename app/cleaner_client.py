"""Cleaner client. All traffic uses Studio's allowlist, credential snapshots and server session.

Preview tickets are bounded, short-lived process memory. Remote contexts and deletion retries are
durable; deleting local history also schedules removal of its encrypted replacement table.
"""
import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from cryptography.fernet import InvalidToken

import httpx
from fastapi import HTTPException

import clock
import connections
import security
import state
import upstream
from studio_native import core

log = logging.getLogger("studio")

TICKET_SECONDS = 540
#: живых билетов предпросмотра на учётку: сверх — вытесняется самый старый свой, другие учётки не страдают
USER_TICKETS = 8
#: всего билетов в процессе — защита памяти
TICKETS_MAX = 64
TICKETS: dict[str, "Preview"] = {}
LOCKS: dict[tuple, tuple[asyncio.Lock, int]] = {}


@dataclass
class Preview:
    user_id: int
    item_id: str
    conn: connections.Connection
    snapshot: tuple = field(repr=False)
    model: str = ""
    messages: list = field(default_factory=list, repr=False)
    remote_id: str = ""
    receipt: str = field(default="", repr=False)
    expires: float = 0
    route: str = "cloud"
    local_model: str = ""


def refused(message: str, status=409):
    return HTTPException(status, {"code": "cleaner", "message": message})


async def call(conn, method, path, *, auth_message: str | None = None, preserve_missing: bool = False, **kwargs):
    connections.check_reachable(conn)
    try:
        response = await upstream.request(conn, method, conn.base_url + "/api/v1" + path,
                                          timeout=kwargs.pop("timeout", httpx.Timeout(180, connect=15)), **kwargs)
    except upstream.UpstreamRefused as exc:
        raise connections.refused(conn, exc) from None
    except httpx.HTTPError:
        raise refused("Cleaner недоступен: данные не отправлены облачной модели", 502) from None
    try:
        return core.cleaner_client_result(response, conn, auth_message, preserve_missing, upstream)
    except ValueError as exc:
        raise refused(*exc.args) from None


async def context(conn, resource: str, item_id: str) -> str:
    key = (resource, item_id, conn.id)
    lock = core.cleaner_route_lock(LOCKS, key, asyncio.Lock)
    try:
        async with lock:
            token = connections.token(conn)
            existing = core.cleaner_context_existing(state.DB, key, conn.base_url, token, security.decrypt, None)
            if existing is not None:
                return existing
            snap = connections.snapshot(conn)
            created = await call(conn, "POST", "/chats", json={"title": "Studio"})
            remote_id = created.get("id")
            if not isinstance(remote_id, str) or not remote_id.isalnum():
                raise refused("Cleaner вернул неверный идентификатор контекста", 502)
            record = uuid.uuid4().hex, remote_id
            handlers = connections.snapshot, security.encrypt, clock.NOW
            if not core.cleaner_commit_personal(state.DB, key, conn, record, (snap, token), handlers):
                raise refused("Запись или подключение изменились: запустите заново")
            return remote_id
    finally:
        core.cleaner_route_unlock(LOCKS, key)


async def prepare(conn, resource, item_id, model, messages, rules=(), *, local=False):
    if not conn.cleaner or not core.cleaner_text_messages(messages):
        raise refused("Через Cleaner можно отправить текст и распознанные документы; изображения не передаются")
    remote = await context(conn, resource, item_id)
    snap = connections.snapshot(conn)
    path = "local-requests" if local else "requests"
    payload = core.cleaner_payload(model, messages, rules, local)
    shown = await call(conn, "POST", f"/chats/{remote}/{path}", json=payload)
    try:
        return core.cleaner_prepare_preview(conn, shown, local, (item_id, snap, model, messages, remote),
                                            (connections.snapshot, Preview, clock.NOW, TICKET_SECONDS))
    except ValueError as exc:
        raise refused(*exc.args) from None


def remember(preview):
    ticket = core.cleaner_add_ticket(TICKETS, preview, clock.NOW, USER_TICKETS, TICKETS_MAX, uuid.uuid4)
    if ticket is None:
        raise refused("Слишком много открытых предпросмотров: повторите позже", 429)
    return ticket


def forget(user_id, item_id=None):
    core.cleaner_ticket_forget(TICKETS, user_id, item_id)


def take(ticket, conn, item_id, model, messages):
    preview = core.cleaner_ticket_take(TICKETS, ticket, conn, item_id, (model, messages), clock.NOW, connections.snapshot)
    if preview is None:
        raise refused("Запрос изменился или предпросмотр истёк: проверьте данные ещё раз")
    return preview


async def events(preview):
    conn, remote = preview.conn, preview.remote_id
    sending = core.cleaner_send_request(preview, connections.snapshot)
    if sending is None:
        raise refused("Подключение изменилось: проверьте запрос ещё раз")
    path, fields = sending
    answer = await call(conn, "POST", path, json=fields)
    endpoint = core.cleaner_events_url(conn, remote, answer)
    if endpoint is None:
        raise refused("Cleaner вернул неверный ответ", 502)
    answer_id, url = endpoint
    done = False
    try:
        async with upstream.stream(conn, "GET", url,
                                   timeout=httpx.Timeout(1900, connect=15)) as response:
            if not response.is_success:
                raise refused("Не удалось прочитать ответ Cleaner", 502)
            kind = ""
            async for line in response.aiter_lines():
                try:
                    kind, data = core.cleaner_event(kind, line, 24_000_000)
                except ValueError as exc:
                    raise refused(str(exc), 502) from None
                if data is not None:
                    if kind == "done":
                        done = True
                    yield kind, data
            if not done:
                raise refused("Cleaner оборвал ответ: сохранена полученная часть", 502)
    finally:
        if not done:
            try:
                async with asyncio.timeout(3):
                    await call(conn, "POST", f"/chats/{remote}/answers/{answer_id}/stop", timeout=3)
            except (HTTPException, httpx.HTTPError, upstream.UpstreamRefused, TimeoutError):
                pass


async def translate(conn, item_id, model, system, text, on_text):
    preview, shown = await prepare(conn, "translate", item_id, model,
                                   [{"role": "system", "content": system}, {"role": "user", "content": text}])
    if not shown["deliverable"]:
        raise refused("Cleaner заблокировал перевод по политике данных")
    answer = ""
    async for kind, data in events(preview):
        translated, error = core.cleaner_translation(kind, data)
        if translated is not None:
            answer = translated
            on_text(answer)
        if error is not None:
            raise refused(error)
    return answer


async def redact(conn, resource, item_id, text):
    remote = await context(conn, resource, item_id)
    result = await call(conn, "POST", f"/chats/{remote}/texts", json={"text": text, "wait": 60})
    job = result.get("item_id")
    deadline = clock.NOW() + 180
    while True:
        action, text = core.cleaner_redaction(result, job, deadline, clock.NOW)
        if action == "done":
            return text
        if action == "invalid":
            raise refused("Cleaner вернул неверный идентификатор задания", 502)
        if action == "timeout":
            raise refused("Cleaner ещё обрабатывает текст: повторите позже")
        if action == "blocked":
            raise refused("Cleaner не разрешил выдачу текста: проверьте политики и распознавание")
        await clock.SLEEP(0.5)
        result = await call(conn, "GET", f"/chats/{remote}/items/{job}")


#: Удалений за проход. Строки берутся с запасом: строки отложенного в этом проходе адреса запросов не тратят.
PURGE_CALLS = 10
PURGE_ROWS = 100
#: Повтор после сбоя — через столько, сколько удаление уже ждёт (повторы удваивают паузу), в этих пределах;
#: счётчика попыток в схеме нет.
RETRY_MIN_SEC = 60
RETRY_MAX_SEC = 3600
#: Адрес убран из списка администратора или копия ключа не расшифровывается (сменён `STUDIO_DATA_KEY`):
#: сам не пройдёт — раз в сутки.
REFUSED_SEC = 86400


def _reject_key(base_url: str, route: int, token: str) -> int:
    """Отложить личный ключ на сутки, снять строки отозванного служебного ключа."""
    return core.cleaner_rejected_key(state.DB, base_url, route, token, security.decrypt, (InvalidToken, ValueError),
                                     (clock.NOW, REFUSED_SEC))


async def purge():
    """Любая неудача откладывает строку (`retry_at`), так что недоступный адрес не держит голову очереди;
    сбой сети, отказ списка, 429 и 403 строки прежнего вида откладывают весь адрес. При 401 (а для шлюза и 403)
    личный ключ откладывается на сутки, служебный снимается; прочие строки идут в том же проходе."""
    plan = core.CleanerPurge(PURGE_CALLS, RETRY_MIN_SEC, RETRY_MAX_SEC, REFUSED_SEC)
    while rows := plan.pending(state.DB, clock.NOW, PURGE_ROWS):
        for row in rows:
            prepared = plan.prepare(state.DB, row, security.decrypt, (InvalidToken, ValueError), clock.NOW)
            if prepared is None:
                continue
            token, target, key = prepared
            conn = connections.Connection(0, row["user_id"], "Cleaner", "openai", row["base_url"], frozenset(), True,
                                          server_only=True, cleaner=True)
            try:
                response = await upstream.request(
                    conn, "DELETE", target, keyless=True,
                    headers=key, timeout=httpx.Timeout(10),
                )
            except upstream.UpstreamRefused:
                plan.defer(state.DB, row, "address", clock.NOW)
                continue
            except httpx.HTTPError:
                plan.defer(state.DB, row, "network", clock.NOW)
                continue
            except ValueError:
                plan.defer(state.DB, row, "retry", clock.NOW)
                continue
            count = plan.complete(state.DB, row, token, response.status_code, clock.NOW, _reject_key)
            if count is not None:
                if row["route"]:
                    log.warning("Cleaner: ключ удаления отвергнут (%d) — из очереди снято контекстов: %d",
                                response.status_code, count)
                else:
                    log.warning("Cleaner: личный ключ удаления отвергнут (%d) — отложено контекстов: %d",
                                response.status_code, count)
                break  # строки других ключей — в этом проходе


def stalled(user_id: int) -> list[dict]:
    """Свои отложенные после неудачи удаления по адресам — для «Хранилища»; чужие строки не считаются."""
    return core.cleaner_stalled_by_owner(state.DB, user_id, clock.NOW())


async def sweep():
    while True:
        try:
            core.cleaner_ticket_expire(TICKETS, clock.NOW)
            await purge()
        except Exception as e:                    # noqa: BLE001 — уборка не должна вставать до перезапуска
            log.warning("Cleaner: сбой уборки (%s)", type(e).__name__)
        await clock.SLEEP(60)
