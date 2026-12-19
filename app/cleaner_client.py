"""Cleaner client. All traffic uses Studio's allowlist, credential snapshots and server session.

Preview tickets are bounded, short-lived process memory. Remote contexts and deletion retries are
durable; deleting local history also schedules removal of its encrypted replacement table.
"""
import asyncio
import json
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

log = logging.getLogger("studio")

TICKET_SECONDS = 540
#: живых билетов предпросмотра на учётку: сверх — вытесняется самый старый свой, другие учётки не страдают
USER_TICKETS = 8
#: всего билетов в процессе — защита памяти
TICKETS_MAX = 64
TICKETS: dict[str, "Preview"] = {}
LOCKS: dict[tuple, asyncio.Lock] = {}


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
    if not response.is_success:
        # Authentication errors use our words; no credential or provider response is echoed.
        message = ((auth_message or upstream.gateway_error(response, conn)) if response.status_code in (401, 403)
                   else upstream.message(response))
        status = (404 if preserve_missing and response.status_code == 404
                  else 502 if response.status_code >= 500 else 409)
        raise refused(message or "Cleaner отказал: запрос не отправлен", status)
    return upstream.json_body(response) if response.status_code != 204 else {}


async def context(conn, resource: str, item_id: str) -> str:
    key = (resource, item_id, conn.id)
    lock = LOCKS.setdefault(key, asyncio.Lock())
    try:
        async with lock:
            token = connections.token(conn)
            row = state.DB.execute("SELECT * FROM cleaner_contexts WHERE resource = ? AND item_id = ?"
                                   " AND connection_id = ?", key).fetchone()
            if row is not None:
                if row["base_url"] == conn.base_url and security.decrypt(row["token_enc"]) == token:
                    return row["remote_id"]
                state.DB.execute("DELETE FROM cleaner_contexts WHERE id = ?", (row["id"],))
            snap = connections.snapshot(conn)
            created = await call(conn, "POST", "/chats", json={"title": "Studio"})
            remote_id = created.get("id")
            if not isinstance(remote_id, str) or not remote_id.isalnum():
                raise refused("Cleaner вернул неверный идентификатор контекста", 502)
            identifier = uuid.uuid4().hex
            table = {"chat": "chats", "translate": "translations"}.get(resource)
            parent = state.DB.execute(f"SELECT 1 FROM {table} WHERE id = ? AND user_id = ?",
                                      (item_id, conn.user_id)).fetchone() if table else None
            if connections.snapshot(conn) != snap or parent is None:
                state.DB.execute("INSERT INTO cleaner_deletions(id, user_id, remote_id, base_url, token_enc, queued)"
                                 " VALUES (?, ?, ?, ?, ?, ?)",
                                 (identifier, conn.user_id, remote_id, conn.base_url, security.encrypt(token), clock.NOW()))
                raise refused("Запись или подключение изменились: запустите заново")
            state.DB.execute("INSERT INTO cleaner_contexts(id,user_id,resource,item_id,connection_id,remote_id,base_url,token_enc,created) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             (identifier, conn.user_id, resource, item_id, conn.id, remote_id,
                              conn.base_url, security.encrypt(token), clock.NOW()))
            return remote_id
    finally:
        # Do not remove a lock while another caller is waiting on it.
        if not lock.locked() and not getattr(lock, "_waiters", None):
            LOCKS.pop(key, None)


async def prepare(conn, resource, item_id, model, messages, rules=(), *, local=False):
    if not conn.cleaner or any(not isinstance(m.get("content"), str) for m in messages):
        raise refused("Через Cleaner можно отправить текст и распознанные документы; изображения не передаются")
    remote = await context(conn, resource, item_id)
    snap = connections.snapshot(conn)
    path = "local-requests" if local else "requests"
    payload = {"messages": messages} if local else {"model": model, "messages": messages, "rules": list(rules)}
    shown = await call(conn, "POST", f"/chats/{remote}/{path}", json=payload)
    if connections.snapshot(conn) != snap:
        raise refused("Подключение изменилось: проверьте запрос ещё раз")
    if not isinstance(shown.get("receipt"), str) or not isinstance(shown.get("messages"), list):
        raise refused("Cleaner вернул неверный предпросмотр", 502)
    preview = Preview(conn.user_id, item_id, conn, snap, model, messages, remote, shown["receipt"],
                      clock.NOW() + TICKET_SECONDS)
    if local:
        destination = shown.get("destination")
        if not isinstance(destination, dict) or not isinstance(destination.get("model"), str) or not isinstance(destination.get("url"), str):
            raise refused("Cleaner не показал назначение локального запроса", 502)
        preview.route, preview.local_model = "local", destination["model"]
    return preview, {k: shown.get(k) for k in ("messages", "counts", "deliverable", "blocked", "leaks", "replacements", "destination", "route")}


def remember(preview):
    for key, old in list(TICKETS.items()):
        if old.expires <= clock.NOW() or (old.user_id, old.item_id) == (preview.user_id, preview.item_id):
            TICKETS.pop(key, None)
    own = [key for key, old in TICKETS.items() if old.user_id == preview.user_id]     # старые — первыми
    for key in own[:max(0, len(own) - USER_TICKETS + 1)]:
        TICKETS.pop(key)
    if len(TICKETS) >= TICKETS_MAX:
        raise refused("Слишком много открытых предпросмотров: повторите позже", 429)
    ticket = uuid.uuid4().hex
    TICKETS[ticket] = preview
    return ticket


def forget(user_id, item_id=None):
    for ticket, preview in list(TICKETS.items()):
        if preview.user_id == user_id and (item_id is None or preview.item_id == item_id):
            TICKETS.pop(ticket, None)


def take(ticket, conn, item_id, model, messages):
    preview = TICKETS.get(ticket)
    if preview is not None and preview.expires <= clock.NOW():
        TICKETS.pop(ticket, None)
        preview = None
    if (preview is None or preview.user_id != conn.user_id or preview.item_id != item_id
            or preview.conn.id != conn.id or preview.model != model or preview.messages != messages
            or preview.expires <= clock.NOW() or preview.snapshot != connections.snapshot(conn)):
        raise refused("Запрос изменился или предпросмотр истёк: проверьте данные ещё раз")
    TICKETS.pop(ticket)
    return preview


async def events(preview):
    conn, remote = preview.conn, preview.remote_id
    if connections.snapshot(conn) != preview.snapshot:
        raise refused("Подключение изменилось: проверьте запрос ещё раз")
    path = "local-requests" if preview.route == "local" else "requests"
    answer = await call(conn, "POST", f"/chats/{remote}/{path}/send", json={"receipt": preview.receipt})
    answer_id = answer.get("item_id")
    if not isinstance(answer_id, str) or not answer_id.isalnum():
        raise refused("Cleaner вернул неверный ответ", 502)
    done = False
    try:
        async with upstream.stream(conn, "GET", f"{conn.base_url}/api/v1/chats/{remote}/answers/{answer_id}/events",
                                   timeout=httpx.Timeout(1900, connect=15)) as response:
            if not response.is_success:
                raise refused("Не удалось прочитать ответ Cleaner", 502)
            kind = ""
            async for line in response.aiter_lines():
                if len(line) > 24_000_000:
                    raise refused("Ответ Cleaner слишком длинный", 502)
                if line.startswith("event: "):
                    kind = line[7:]
                elif line.startswith("data: "):
                    try:
                        data = json.loads(line[6:])
                    except ValueError:
                        raise refused("Cleaner оборвал ответ", 502) from None
                    if not isinstance(data, dict):
                        raise refused("Cleaner вернул неверный ответ", 502)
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
        if isinstance(data.get("text"), str):
            answer = data["text"]
            on_text(answer)
        if kind == "done" and data.get("status") != "done":
            raise refused(data.get("error") or "Перевод оборвался")
    return answer


async def redact(conn, resource, item_id, text):
    remote = await context(conn, resource, item_id)
    result = await call(conn, "POST", f"/chats/{remote}/texts", json={"text": text, "wait": 60})
    job = result.get("item_id")
    deadline = clock.NOW() + 180
    while result.get("status") in ("queued", "running"):
        if not isinstance(job, str) or not job.isalnum():
            raise refused("Cleaner вернул неверный идентификатор задания", 502)
        if clock.NOW() >= deadline:
            raise refused("Cleaner ещё обрабатывает текст: повторите позже")
        await clock.SLEEP(0.5)
        result = await call(conn, "GET", f"/chats/{remote}/items/{job}")
    if not result.get("deliverable") or not isinstance(result.get("sanitized"), str):
        raise refused("Cleaner не разрешил выдачу текста: проверьте политики и распознавание")
    return result["sanitized"]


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


def _pause(row) -> float:
    return min(max(clock.NOW() - row["queued"], RETRY_MIN_SEC), RETRY_MAX_SEC)


def _reject_key(base_url: str, route: int, token: str) -> int:
    """Отложить личный ключ на сутки, снять строки отозванного служебного ключа."""
    gone = []
    for row in state.DB.execute("SELECT id, token_enc FROM cleaner_deletions WHERE route = ? AND base_url = ?",
                                (route, base_url)).fetchall():
        try:
            if security.decrypt(row["token_enc"]) == token:
                gone.append(row["id"])
        except (InvalidToken, ValueError):
            continue
    retry_at = clock.NOW() + REFUSED_SEC
    for start in range(0, len(gone), 500):
        part = gone[start:start + 500]
        marks = ",".join("?" * len(part))
        if route:
            state.DB.execute(f"DELETE FROM cleaner_deletions WHERE id IN ({marks})", part)
        else:
            state.DB.execute(f"UPDATE cleaner_deletions SET retry_at = MAX(retry_at, ?) WHERE id IN ({marks})",
                             (retry_at, *part))
    return len(gone)


async def purge():
    """Любая неудача откладывает строку (`retry_at`), так что недоступный адрес не держит голову очереди;
    сбой сети, отказ списка, 429 и 403 строки прежнего вида откладывают весь адрес. При 401 (а для шлюза и 403)
    личный ключ откладывается на сутки, служебный снимается; прочие строки идут в том же проходе."""
    postponed, refused, calls = set(), set(), 0

    def later(row, seconds, whole_address=False):
        if whole_address:
            postponed.add(row["base_url"])
            state.DB.execute("UPDATE cleaner_deletions SET retry_at = ? WHERE base_url = ? AND retry_at <= ?",
                             (clock.NOW() + seconds, row["base_url"], clock.NOW()))
        else:
            state.DB.execute("UPDATE cleaner_deletions SET retry_at = ? WHERE id = ?", (clock.NOW() + seconds, row["id"]))

    again = True
    while again and calls < PURGE_CALLS:
        again = False
        rows = state.DB.execute("SELECT * FROM cleaner_deletions WHERE retry_at <= ? ORDER BY queued LIMIT ?",
                                (clock.NOW(), PURGE_ROWS)).fetchall()
        for row in rows:
            if row["base_url"] in postponed:
                continue
            if calls >= PURGE_CALLS:
                break
            conn = connections.Connection(0, row["user_id"], "Cleaner", "openai", row["base_url"], frozenset(), True,
                                          server_only=True, cleaner=True)
            try:
                token = security.decrypt(row["token_enc"])
            except (InvalidToken, ValueError):
                later(row, REFUSED_SEC)
                continue
            credential = row["base_url"], row["route"], token
            if credential in refused:      # строки этого ключа уже обработаны
                continue
            calls += 1
            # контекст шлюза Cleaner (`route`): служебный ключ — только в X-Cleaner-Key, `Authorization` там — провайдера
            key = {"X-Cleaner-Key": token} if row["route"] else {"Authorization": f"Bearer {token}"}
            try:
                response = await upstream.request(
                    conn, "DELETE", f'{row["base_url"]}/api/v1/chats/{row["remote_id"]}', keyless=True,
                    headers=key, timeout=httpx.Timeout(10),
                )
            except upstream.UpstreamRefused:
                later(row, REFUSED_SEC, whole_address=True)
                continue
            except httpx.HTTPError:
                later(row, _pause(row), whole_address=True)
                continue
            except ValueError:
                later(row, _pause(row))
                continue
            if response.status_code in (204, 404):
                state.DB.execute("DELETE FROM cleaner_deletions WHERE id = ?", (row["id"],))
            elif response.status_code == 401 or (row["route"] and response.status_code == 403):
                refused.add(credential)
                count = _reject_key(*credential)
                if row["route"]:
                    log.warning("Cleaner: ключ удаления отвергнут (%d) — из очереди снято контекстов: %d",
                                response.status_code, count)
                else:
                    log.warning("Cleaner: личный ключ удаления отвергнут (%d) — отложено контекстов: %d",
                                response.status_code, count)
                again = True                             # строки других ключей — в этом проходе
                break
            elif response.status_code in (403, 429):
                # Cleaner throttles bad keys by source address. Do not lock out active Studio users
                # by repeatedly retrying revoked cleanup credentials on the same host.
                later(row, 3600, whole_address=True)
            else:
                later(row, _pause(row))


def stalled(user_id: int) -> list[dict]:
    """Свои отложенные после неудачи удаления по адресам — для «Хранилища»; чужие строки не считаются."""
    return [{"base_url": r["base_url"], "count": r["n"]} for r in state.DB.execute(
        "SELECT base_url, COUNT(*) AS n FROM cleaner_deletions WHERE user_id = ? AND retry_at > ?"
        " GROUP BY base_url ORDER BY base_url", (user_id, clock.NOW()))]


async def sweep():
    while True:
        try:
            for ticket, preview in list(TICKETS.items()):
                if preview.expires <= clock.NOW():
                    TICKETS.pop(ticket, None)
            await purge()
        except Exception as e:                    # noqa: BLE001 — уборка не должна вставать до перезапуска
            log.warning("Cleaner: сбой уборки (%s)", type(e).__name__)
        await clock.SLEEP(60)
