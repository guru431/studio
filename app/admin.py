"""Панель администратора (спека, раздел 7.10): пользователи, их подключения и разделы, список разрешённых
адресов, хранилище (шара, копия базы, очередь удаления числом) и проверка копии базы (manage.verify_backup:
поднимется ли из неё студия — только числа).

Чужую историю панель не отдаёт: ответы о пользователях — только поля учётки и число подключений,
о хранилище — без пользователей, путей и объёмов чужих файлов.
Журнал — только id: логины, имена, пароли и пути туда не пишутся.
"""
import asyncio
import concurrent.futures
import fnmatch
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
from contextlib import nullcontext
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, StringConstraints

import access
import account
import auth
import account_mail
import bridge
import chat
import cleaner_route
import clock
import connections
import email_accounts
import jobs
import knowledge
import ldap_auth
import manage
import mcp_client
import mcp_sources
import media
import media_proxy
import media_workbench
import operations
import profiles
import push
import roles
import sections
import security
import security_log
import site_https
import skills
import state
import studio_cli
import upstream

NAME_MAX = 64
RECENT_SEC = 3600
PRESENT_SEC = 45                        # browser heartbeat every 15 seconds

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/admin", dependencies=[Depends(auth.require_admin)])


@router.get("/studio-cli")
async def studio_cli_settings():
    return studio_cli.settings()


@router.put("/studio-cli")
async def save_studio_cli(request: Request):
    return await studio_cli.save(request)


@router.get("/studio-cli/checks")
async def studio_cli_checks():
    return {row["kind"]: {"ok": bool(row["ok"]), "checked": row["checked"]} for row in
            state.DB.execute("SELECT kind, checked, ok FROM studio_android_checks")}


@router.post("/studio-cli/checks/{kind}")
async def check_studio_cli(request: Request, kind: Literal["text", "tools", "vision"]):
    import studio_cli_api
    uid = request.state.user.id
    studio_cli.require(uid)
    if kind == "vision" and not studio_cli.vision():
        raise HTTPException(409, {"code": "unsupported", "message": "Сначала включите анализ изображений Android"})
    result = await studio_cli_api.probe(uid, kind)
    auth.recheck(request)
    auth.require_admin(request)
    studio_cli.require(uid)
    if not result or result.get("warning") == "changed":
        raise HTTPException(409, {"code": "conflict", "message": "Настройки изменились"})
    state.DB.execute("INSERT OR REPLACE INTO studio_android_checks(kind,checked,ok) VALUES(?,?,?)",
                     (kind, clock.NOW(), int("model" in result)))
    return await studio_cli_checks()


@router.get("/media-download-proxy")
async def get_media_download_proxy():
    proxy = media_proxy.server()
    return {"address": media_proxy.address(proxy.url) if proxy else None}


@router.put("/media-download-proxy")
async def put_media_download_proxy(request: Request):
    url = await media_proxy.read_url(request)
    return {"address": media_proxy.save_server(url)}


class UserPatch(BaseModel):
    login: str | None = Field(None, max_length=64)
    name: str | None = Field(None, max_length=NAME_MAX)
    is_admin: bool | None = None
    disabled: bool | None = None
    password: str | None = Field(None, max_length=security.PASSWORD_MAX)


class LdapLink(BaseModel):
    login: str = Field(min_length=1, max_length=254)
    password: str = Field(max_length=security.PASSWORD_MAX)


class Allowlist(BaseModel):
    entries: list[str]
    comments: dict[str, Annotated[str, StringConstraints(strip_whitespace=True, max_length=240)]] | None = None
    expected_entries: list[str] | None = None


@router.get("/smtp")
async def smtp_settings():
    return account_mail.public_settings()


@router.get("/smtp/status")
async def smtp_status():
    return account_mail.delivery_status(account_mail.settings())


@router.put("/smtp")
async def save_smtp_settings(body: account_mail.Settings, request: Request):
    previous = account_mail.settings()
    config = account_mail.prepare_settings(body)
    if previous["host"] and account_mail.destination(config) != account_mail.destination(previous):
        await auth.confirm_password(request.state.user.id, body.admin_password, "настройка SMTP",
                                    digest=request.state.digest)
        auth.recheck(request)
        auth.require_admin(request)
        if previous != account_mail.settings():
            raise HTTPException(409, {"code": "smtp_changed", "message": "Настройки SMTP изменились. Обновите страницу"})
    return account_mail.save_settings(config, previous)


@router.post("/smtp/check")
async def check_smtp_settings():
    return await account_mail.check()


@router.get("/https")
async def https_settings():
    return site_https.settings()


@router.put("/https")
async def apply_https(request: Request):
    return await site_https.apply(request)


def require_local_admin(request: Request) -> auth.User:
    user = auth.require_admin(request)
    row = state.DB.execute("SELECT ldap_guid FROM users WHERE id=?", (user.id,)).fetchone()
    if row is None or row[0] is not None:
        raise HTTPException(403, {"code": "ldap_local_admin", "message": "Подключение LDAP настраивает локальный администратор"})
    return user


@router.get("/ldap", dependencies=[Depends(require_local_admin)])
async def ldap_settings():
    return ldap_auth.public_settings()


async def _ldap_candidate(body: ldap_auth.SettingsIn, request: Request, *, check: bool) -> dict:
    admin = require_local_admin(request)
    await auth.confirm_password(admin.id, body.admin_password, "настройка LDAP", digest=request.state.digest)
    previous = ldap_auth.configuration()
    candidate = ldap_auth.prepare(body, previous)
    if check or body.enabled:
        try:
            await asyncio.to_thread(ldap_auth.check, candidate)
        except ValueError:
            raise HTTPException(422, {"code": "ldap_settings", "message": "Проверьте адрес LDAP, DN и пароль служебной учётки"}) from None
        except ldap_auth.Unavailable:
            raise HTTPException(503, {"code": "ldap_connection", "message": "Не удалось проверить TLS, служебную учётку или DN в LDAP"}) from None
    auth.recheck(request)
    require_local_admin(request)
    if ldap_auth.configuration() != previous:
        raise HTTPException(409, {"code": "ldap_changed", "message": "Настройки LDAP изменились. Обновите страницу"})
    return candidate


@router.put("/ldap")
async def save_ldap_settings(body: ldap_auth.SettingsIn, request: Request):
    config = await _ldap_candidate(body, request, check=False)
    result = await ldap_auth.save(config)
    log.info("администратор %d: сохранены настройки LDAP (enabled=%s)", request.state.user.id, result["enabled"])
    return result


@router.post("/ldap/check")
async def check_ldap_settings(body: ldap_auth.SettingsIn, request: Request):
    await _ldap_candidate(body, request, check=True)
    return {"ok": True}


@router.get("/cleaner")
async def cleaner_settings():
    return cleaner_route.public_settings()


@router.put("/cleaner")
async def save_cleaner_settings(body: cleaner_route.SettingsIn):
    was_forced = cleaner_route.forced()
    settings = cleaner_route.save_settings(body)
    if was_forced and not settings["forced"]:
        knowledge.queue_missing_vectors()
    return settings


@router.post("/cleaner/check")
async def check_cleaner_settings():
    return await cleaner_route.check()


USERS_SQL = ("SELECT u.id, u.login, u.name, u.is_admin, u.disabled, u.created, u.email, u.ldap_guid, u.last_activity,"
             " (SELECT subject FROM cleaner_oidc_subjects WHERE user_id = u.id) AS cleaner_oidc_subject,"
             " (SELECT COUNT(*) FROM connections c WHERE c.user_id = u.id) AS connections,"
             " (SELECT json_group_array(json_array(id, name)) FROM (SELECT g.id, g.name FROM access_group_members m"
             "   JOIN access_groups g ON g.id = m.group_id WHERE m.user_id = u.id ORDER BY g.id))"
             " AS access_groups FROM users u")


def _user_out(uid: int) -> dict:
    row = state.DB.execute(USERS_SQL + ' WHERE u.id = ?', (uid,)).fetchone()
    if row is None:
        raise HTTPException(404, {"code": "gone", "message": "такого пользователя нет"})
    return _user_doc(row)


def _user_doc(row) -> dict:
    groups = json.loads(row["access_groups"])
    return {"id": row["id"], "login": row["login"], "name": row["name"], "is_admin": bool(row["is_admin"]),
            "email": row["email"],
            "disabled": bool(row["disabled"]), "created": row["created"], "connections": row["connections"],
            "ldap": row["ldap_guid"] is not None,
            "groups": [gid for gid, _ in groups], "group_names": [name for _, name in groups]}


def _login(text: str) -> str:
    login = text.strip().lower()
    if not re.fullmatch(auth.LOGIN_RE, login):
        raise HTTPException(422, {"code": "login", "message": "логин — 2–32 знака: латиница, цифры, . _ -"})
    return login


def _taken() -> HTTPException:
    return HTTPException(409, {"code": "taken", "message": "такой логин уже есть"})


def _name(text: str) -> str:
    name = text.strip()
    if not name:
        raise HTTPException(422, {"code": "name", "message": "нужно имя"})
    return name


def _self(admin: auth.User, uid: int) -> None:
    if admin.id == uid:
        raise HTTPException(409, {"code": "self", "message": "себя отключить, разжаловать и удалить нельзя"})


@router.get("/users")
async def list_users():
    now = clock.NOW()
    busy = jobs.active_users(now)
    present = {row[0] for row in state.DB.execute("SELECT DISTINCT user_id FROM sessions WHERE expires > ? AND present > ?",
                                                  (now, now - PRESENT_SEC))}
    items = []
    for row in state.DB.execute(USERS_SQL + ' ORDER BY u.id'):
        uid, last = row["id"], row["last_activity"]
        online = not row["disabled"] and uid in present
        recently_active = not row["disabled"] and last is not None and now - last < RECENT_SEC
        status = "inactive"
        if not row["disabled"]:
            if uid in busy:
                status = "working"
            elif recently_active:
                status = "recent"
        item = {**_user_doc(row), "activity": status, "last_activity": last, "online": online,
                "recently_active": recently_active}
        if state.CFG.cleaner_oidc is not None:
            item["cleaner_oidc_subject"] = row["cleaner_oidc_subject"]
        items.append(item)
    return {"items": items, "ldap_configured": ldap_auth.configured()}


@router.post("/users", status_code=201)
async def create_user():
    raise HTTPException(410, {"code": "invite", "message": "Создавайте пользователей приглашением на email"})


@router.post("/users/{uid}/password-link", status_code=204)
async def send_password_link(uid: int, request: Request):
    user = _user_out(uid)
    if user["ldap"]:
        raise HTTPException(409, {"code": "ldap_password", "message": "Пароль этой учётной записи меняется в Active Directory"})
    if uid == request.state.user.id:
        raise HTTPException(409, {"code": "self", "message": "свой пароль меняют в «Настройках» → «Защита»"})
    if user["disabled"] or not user["email"]:
        raise HTTPException(409, {"code": "email", "message": "Нужна активная учётка с подтверждённой почтой."})
    if not account_mail.configured(account_mail.settings()):
        raise account_mail.unset()
    email_accounts.throttle("forgot-user", str(uid), 5, 900)
    token = email_accounts.new_token(uid, "reset", user["email"], email_accounts.RESET_SEC)
    try:
        await email_accounts.recovery_mail(token, user["email"], auth.request_origin(request), admin=True)
        auth.recheck(request)
    except HTTPException:
        state.DB.execute("DELETE FROM email_tokens WHERE digest=?", (security.digest(token),))
        email_accounts.refund("forgot-user", str(uid))
        raise
    log.info("пользователь %d: отправлена ссылка для нового пароля", uid)
    return Response(status_code=204)


@router.post("/users/{uid}/ldap", status_code=204)
async def link_ldap(uid: int, body: LdapLink, request: Request, admin: auth.User = Depends(auth.require_admin)):
    user = _user_out(uid)
    if user["ldap"]:
        raise HTTPException(409, {"code": "ldap_linked", "message": "Учётная запись уже связана с LDAP"})
    account.keep_active_admin(uid)
    await auth.confirm_password(admin.id, body.password, "привязка LDAP", digest=request.state.digest)
    try:
        guid = await ldap_auth.query(ldap_auth.find_user, body.login.strip())
    except ldap_auth.Unavailable:
        raise HTTPException(503, {"code": "ldap_unavailable", "message": "Каталог LDAP временно недоступен"}) from None
    if guid is None:
        raise HTTPException(422, {"code": "ldap_user", "message": "Учётная запись AD с доступом к Studio не найдена"})
    auth.recheck(request)
    auth.require_admin(request)
    state.DB.execute("BEGIN")
    try:
        account.keep_active_admin(uid)
        # У связанной учётки уникальная метка для токенов вместо локального пароля.
        changed = state.DB.execute("UPDATE users SET ldap_guid=?, pw_hash=?, password_reset=NULL"
                                   " WHERE id=? AND ldap_guid IS NULL", (guid, "ldap:" + security.new_token(), uid)).rowcount
        if not changed:
            raise HTTPException(409, {"code": "ldap_linked", "message": "Учётная запись уже связана с LDAP или удалена"})
        digests = auth.end_sessions(uid)
        state.DB.execute("DELETE FROM email_tokens WHERE user_id=?", (uid,))
        security_log.record(uid, "ldap_link")
        state.DB.execute("COMMIT")
    except sqlite3.IntegrityError:
        state.DB.execute("ROLLBACK")
        raise HTTPException(409, {"code": "ldap_linked", "message": "У этой учётной записи AD уже есть привязка"}) from None
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    auth.forget_sessions(uid, digests)
    return Response(status_code=204)


@router.patch("/users/{uid}")
async def patch_user_route(uid: int, body: UserPatch, request: Request, admin: auth.User = Depends(auth.require_admin)):
    return await patch_user(uid, body, admin, request=request)


async def patch_user(uid: int, body: UserPatch, admin: auth.User, *, request: Request | None = None):
    user = _user_out(uid)                                      # нет такого — 404 до всяких проверок
    if body.disabled or body.is_admin is False:
        _self(admin, uid)
    if body.password is not None and uid == admin.id:
        # свой — только с текущим (POST /api/me/password): иначе получивший телефон открытым на минуту
        # сменил бы пароль и потом открывал бы запертую студию сам (спека screen-lock, раздел 4)
        raise HTTPException(409, {"code": "self", "message": "свой пароль меняют в «Настройках» → «Защита»"})
    changes = {}
    if body.login is not None:
        changes["login"] = _login(body.login)               # сессии — по id: переименование их не гасит
    if body.name is not None:
        changes["name"] = _name(body.name)
    if body.is_admin is not None:
        changes["is_admin"] = int(body.is_admin)
    if body.disabled is not None:
        changes["disabled"] = int(body.disabled)
    if body.password is not None:
        if user["ldap"]:
            raise HTTPException(409, {"code": "ldap_password", "message": "Пароль этой учётной записи меняется в Active Directory"})
        auth.validate_new_password(body.password)
        changes["pw_hash"] = await asyncio.to_thread(security.hash_password, body.password)
        # владелец после входа увидит совет проверить сессии и сделать аварийный выход (account.py)
        changes["password_reset"] = clock.NOW()
    if body.disabled is False and user["disabled"] and user["ldap"]:
        guid = state.DB.execute("SELECT ldap_guid FROM users WHERE id=?", (uid,)).fetchone()[0]
        try:
            allowed = await ldap_auth.query(ldap_auth.eligible, [guid])
        except ldap_auth.Unavailable:
            raise HTTPException(503, {"code": "ldap_unavailable", "message": "Каталог LDAP временно недоступен"}) from None
        if guid not in allowed:
            raise HTTPException(409, {"code": "ldap_user", "message": "Учётная запись AD с доступом к Studio не найдена"})
        operations.check(uid, allow_disabled=True)
    if request is not None:
        auth.recheck(request)
        admin = auth.require_admin(request)
    with operations.barrier(uid) if body.disabled else nullcontext():
        return await _apply_user_patch(uid, body, admin, changes)


async def _apply_user_patch(uid: int, body: UserPatch, admin: auth.User, changes: dict):
    state.DB.execute("BEGIN")
    try:
        was = state.DB.execute("SELECT is_admin, ldap_guid FROM users WHERE id = ?", (uid,)).fetchone()
        if body.password is not None and was is not None and was["ldap_guid"] is not None:
            raise HTTPException(409, {"code": "ldap_password", "message": "Пароль этой учётной записи меняется в Active Directory"})
        if body.disabled or body.is_admin is False:
            account.keep_active_admin(uid)
        if changes:
            cols = ", ".join(f"{k} = ?" for k in changes)    # имена — из кода выше, не из запроса
            state.DB.execute(f"UPDATE users SET {cols} WHERE id = ?", (*changes.values(), uid))
        if was is not None and body.is_admin is not None and bool(was["is_admin"]) != body.is_admin:
            security_log.record(uid, "admin_grant" if body.is_admin else "admin_revoke")   # без адреса администратора
        digests = auth.end_sessions(uid) if body.disabled or body.password is not None else []
        if body.disabled or body.is_admin is False:
            email_accounts.revoke_invited_by(uid)
        state.DB.execute("COMMIT")
    except sqlite3.IntegrityError:
        state.DB.execute("ROLLBACK")
        raise _taken() from None
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    auth.forget_sessions(uid, digests)
    if body.password is not None:      # в журнал владельца: без адреса и устройства администратора
        security_log.record(uid, "password_reset")
    log.info("администратор %d: пользователь %d изменён (%s)", admin.id, uid,
             ", ".join(sorted(k if k != "pw_hash" else "password" for k in changes if k != "password_reset")) or "ничего")
    if body.disabled:
        # мосты — 4403 (вернутся после «Включить»; прежние — 4401); смена пароля их не рвёт: ключ устройства
        # самостоятелен (спека 6.2)
        await account.stop_disabled_user(uid)
    return _user_out(uid)


@router.delete("/users/{uid}")
async def delete_user(uid: int, admin: auth.User = Depends(auth.require_admin)):
    _self(admin, uid)
    _user_out(uid)
    pending = await account.delete_user_data(uid, allow_disabled=True)
    log.info("администратор %d: пользователь %d удалён вместе с историей, файлов в очереди удаления — %d",
             admin.id, uid, pending)
    return {"pending_files": pending}


#: проба шары — не дольше; ответ панели — словами
PROBE_SEC = 5
#: идущая проба (concurrent.futures.Future): пока висит, новая не начинается — зависшая CIFS держит
#: один поток, а не по потоку на каждое «Обновить»
PROBE: "concurrent.futures.Future | None" = None


def _probe(media_dir: Path) -> dict:
    """В потоке: место на шаре и копии базы (manage.backup). Каталога медиа нет (шара не
    смонтирована) — OSError наружу; каталога копий нет — копий нет; список не прочитался — неизвестно."""
    disk = shutil.disk_usage(media_dir)
    share = {"state": "ok", "free": disk.free, "total": disk.total}
    try:
        names = sorted(e.name for e in os.scandir(media_dir / "backup")
                       if fnmatch.fnmatchcase(e.name, manage.BACKUP_GLOB))
        newest = (media_dir / "backup" / names[-1]).stat().st_mtime if names else None
    except FileNotFoundError:
        names, newest = [], None
    except OSError as e:
        log.warning("хранилище: список копий базы не прочитан (%s)", type(e).__name__)
        return {"share": share, "backup": {"state": "unknown"}}
    return {"share": share, "backup": {"state": "ok", "copies": len(names), "at": newest} if names else {"state": "none"}}


def _daemon(name: str, fn, *args) -> concurrent.futures.Future:
    """Свой поток-демон, а не пул asyncio.to_thread: зависший не занимает пул службы и не держит её остановку."""
    fut = concurrent.futures.Future()

    def run():
        try:
            fut.set_result(fn(*args))
        except BaseException as e:            # noqa: BLE001 — итог (и отказ) забирает запрос
            fut.set_exception(e)

    threading.Thread(target=run, name=name, daemon=True).start()
    return fut


def _start_probe(media_dir: Path) -> concurrent.futures.Future:
    return _daemon("studio-probe", _probe, media_dir)


@router.get("/storage")
async def get_storage():
    """Хранилище без чужой истории: доступность шары и свободное место, возраст последней копии базы,
    очередь удаления — только числом (без пользователей и путей), итог последней чистки «сирот» (media.orphans:
    время и число, null — прохода не было). Шара не ответила за PROBE_SEC —
    «не отвечает», а не ожидание до таймаута Apache."""
    global PROBE
    if PROBE is None or PROBE.done():
        PROBE = _start_probe(state.CFG.media_dir)
    files, since = media.waiting()
    copy = manage.last_copy(state.DB)
    out = {"pending": {"files": files, "since": since}, "orphans": media.orphans(), "check": _last_check(),
           "copy": {"ok": copy["ok"], "at": copy["at"]} if copy else None, "stale_sec": COPY_STALE_SEC}
    probe = asyncio.wrap_future(PROBE)
    done, _ = await asyncio.wait({probe}, timeout=PROBE_SEC)
    if not done:
        # отказ, пришедший позже, забрать здесь: иначе asyncio запишет в журнал его текст — с путём
        probe.add_done_callback(lambda f: f.cancelled() or f.exception())
        log.warning("хранилище: проба не ответила за %s с", PROBE_SEC)
        return out | {"share": {"state": "stalled", "message": "хранилище не отвечает"}, "backup": {"state": "unknown"}}
    try:
        found = probe.result()
    except OSError as e:
        log.warning("хранилище: недоступно (%s)", type(e).__name__)
        return out | {"share": {"state": "down", "message": "хранилище недоступно"}, "backup": {"state": "unknown"}}
    backup = found["backup"]                  # итог пробы общий для запросов, ждавших её: не править
    if backup.get("at") is not None:
        backup = backup | {"age": clock.NOW() - backup["at"]}
    return out | {"share": found["share"], "backup": backup}


#: идущая или последняя проверка копии базы (manage.verify_backup) — одна за раз; итог живёт в памяти
#: службы до следующей проверки
CHECK: "concurrent.futures.Future | None" = None
CHECK_FAILED = {"ok": False, "problems": ["проверка копии не удалась — повторите на хосте: manage.py verify-backup"]}


def _check_backup() -> dict:
    """В потоке: проверка новейшей копии; журнал — только ok или fail, без чисел и путей."""
    try:
        result = manage.verify_backup()
    except Exception as e:                    # noqa: BLE001 — текст отказа может нести путь
        log.warning("backup-check: fail (%s)", type(e).__name__)
        return CHECK_FAILED
    log.info("backup-check: %s", "ok" if result["ok"] else "fail")
    return result


@router.post("/backup-check", status_code=202)
async def start_backup_check(admin: auth.User = Depends(auth.require_admin)):
    """Проверка копии базы потоком-демоном: долгая (копия на локальный диск, stat каждого файла шары)."""
    global CHECK
    if CHECK is not None and not CHECK.done():
        raise HTTPException(409, {"code": "running", "message": "проверка копии уже идёт"})
    loop = asyncio.get_running_loop()
    CHECK = _daemon("studio-backup-check", _check_backup)
    # итог — и в settings, как у ночной проверки (с цикла событий: state.DB — его соединение)
    CHECK.add_done_callback(lambda done: loop.call_soon_threadsafe(_record_panel_check, done))
    log.info("администратор %d: проверка копии базы", admin.id)
    return {"state": "running"}


@router.get("/status")
async def service_status():
    import studio_cli_api
    now = clock.NOW()
    storage = await get_storage()
    worker = await media_workbench.capabilities()
    cleaner = state.DB.execute("SELECT count(*) AS total, MIN(queued) AS oldest FROM cleaner_deletions").fetchone()
    expiring = state.DB.execute(
        "SELECT (SELECT count(*) FROM project_members WHERE expires > ? AND expires <= ?) +"
        " (SELECT count(*) FROM chat_project_members WHERE expires > ? AND expires <= ?)",
        (now, now + 86400, now, now + 86400)).fetchone()[0]
    failures = state.DB.execute(
        "SELECT COALESCE(SUM(CASE WHEN kind = 'login_fail' THEN count ELSE 0 END), 0) AS login,"
        " COALESCE(SUM(CASE WHEN kind = 'unlock_fail' AND detail = 'pin' THEN count ELSE 0 END), 0) AS pin,"
        " COALESCE(SUM(CASE WHEN kind = 'login_fail' AND u.ldap_guid IS NOT NULL THEN count ELSE 0 END), 0) AS ldap"
        " FROM security_events e JOIN users u ON u.id = e.user_id"
        " WHERE e.created >= ? AND kind IN ('login_fail', 'unlock_fail')", (now - 3600,)).fetchone()
    check = storage["check"]
    return {"share": storage["share"]["state"], "media_worker": worker["ready"], "media_pending": storage["pending"],
            "studio_cli": {"buffered_bytes": studio_cli_api.buffered, "refusals": studio_cli_api.refusals},
            "cleaner_pending": dict(cleaner), "access_expiring": expiring, "failures_hour": dict(failures),
            "backup_check": {k: check[k] for k in ("ok", "at", "skipped")} if check else None,
            "rehearsal": manage.last_rehearsal(state.DB)}


def _record_panel_check(done: concurrent.futures.Future) -> None:
    """Итог проверки из панели — последним итогом; администратор видит его сам, уведомлять не о чем.
    Отказ самой проверки (CHECK_FAILED) — без чисел, не записывается."""
    result = None if done.cancelled() or done.exception() else done.result()
    if result is not None and result is not CHECK_FAILED:
        manage.record_check(state.DB, result, notified=True)


def _last_check() -> "dict | None":
    """Последний записанный итог проверки новейшей копии (ночной или из панели) с возрастом; None — не было."""
    last = manage.last_check(state.DB)
    return None if last is None else {k: last[k] for k in ("ok", "problems", "at", "backup_at")} | {
        "skipped": bool(last.get("skipped")), "age": clock.NOW() - last["at"]}


#: как часто служба смотрит итоги копирования и проверки, записанные другим процессом
CHECK_WATCH_SEC = 900
#: копия — раз в сутки в 04:30: последний итог копирования старше полутора суток — копия пропущена (и панель —
#: красным: значение уходит ей в `/api/admin/storage`)
COPY_STALE_SEC = 36 * 3600
#: push и ntfy администраторам на языках подписки (английские — как в en.js)
CHECK_NOTICE = {"ru": "Копия базы не поднимается: проблем — {}. Подробности — «Администрирование» → «Хранилище»",
                "en": "Database backup cannot be restored: {} issues. See Administration → Storage"}
COPY_NOTICE = {"ru": "Не удалось выполнить резервное копирование базы. Подробности — «Администрирование» → «Хранилище»",
               "en": "Database backup failed. See Administration → Storage"}
STALE_NOTICE = {"ru": f"Резервная копия базы не запускалась больше {COPY_STALE_SEC // 3600} ч."
                      " Подробности — «Администрирование» → «Хранилище»",
                "en": f"Database backup has not run for more than {COPY_STALE_SEC // 3600} h. See Administration → Storage"}


def notify_failed_check() -> int:
    """Провальный итог, о котором ещё не сообщали, — push и ntfy активным администраторам, один раз:
    отметка `notified` ставится сравнением с прочитанным значением, новый итог между чтением и отметкой
    достанется следующему проходу. Возвращает число уведомлённых."""
    notified = set()
    for key, tag in ((manage.COPY_KEY, "backup-copy"), (manage.CHECK_KEY, "backup-check")):
        row = state.DB.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        last = json.loads(row["value"]) if row else None
        if last is None or last["notified"]:
            continue
        admins = [r["id"] for r in state.DB.execute("SELECT id FROM users WHERE is_admin = 1 AND disabled = 0")]
        if not admins:
            continue
        marked = json.dumps(last | {"notified": True})
        if state.DB.execute("UPDATE settings SET value = ? WHERE key = ? AND value = ?",
                            (marked, key, row["value"])).rowcount != 1:
            continue
        notice = COPY_NOTICE if key == manage.COPY_KEY else {
            lang: text.format(last["problems"]) for lang, text in CHECK_NOTICE.items()}
        for uid in admins:
            push.notify_later(uid, notice, "admin", tag, title=push.STUDIO)
        notified.update(admins)
        log.warning("%s: уведомлены администраторы (%d)", tag, len(admins))
    return len(notified)


def notify_stale_copy() -> int:
    """Копия не запускалась (таймер выключен, юнит упал до manage.py, блокировка не взята): итог копирования
    старше COPY_STALE_SEC — push и ntfy активным администраторам один раз, отметкой `stale` в той же записи;
    новый итог manage.py её сбрасывает. До первой попытки отсчёт ведётся от первого запуска службы."""
    key = manage.COPY_KEY
    row = state.DB.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        key = "backup_first_due"
        state.DB.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                         (key, json.dumps({"at": clock.NOW()})))
        row = state.DB.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    last = json.loads(row["value"]) if row else None
    if last is None or last.get("stale") or clock.NOW() - last["at"] <= COPY_STALE_SEC:
        return 0
    admins = [r["id"] for r in state.DB.execute("SELECT id FROM users WHERE is_admin = 1 AND disabled = 0")]
    if not admins:
        return 0
    if state.DB.execute("UPDATE settings SET value = ? WHERE key = ? AND value = ?",
                        (json.dumps(last | {"stale": True}), key, row["value"])).rowcount != 1:
        return 0
    for uid in admins:
        push.notify_later(uid, STALE_NOTICE, "admin", "backup-stale", title=push.STUDIO)
    log.warning("backup-stale: уведомлены администраторы (%d)", len(admins))
    return len(admins)


async def _watch_checks() -> None:
    while True:
        try:
            notify_failed_check()
            notify_stale_copy()
        except Exception as e:                    # noqa: BLE001 — наблюдение не должно вставать
            log.warning("backup-check: сбой наблюдения (%s)", type(e).__name__)
        await clock.SLEEP(CHECK_WATCH_SEC)


def start_check_watch() -> asyncio.Task:
    """Первый проход — сразу: провал, записанный, пока служба не работала, сообщается после старта."""
    return asyncio.create_task(_watch_checks())


@router.get("/backup-check")
async def get_backup_check():
    """{state: idle|running|done, result?}: итог — только числа и слова, без путей, логинов и имён."""
    if CHECK is None:
        return {"state": "idle"}
    if not CHECK.done():
        return {"state": "running"}
    return {"state": "done", "result": CHECK.result()}


class ChatSettingsIn(BaseModel):
    tool_rounds: int = Field(ge=chat.ROUNDS_MIN, le=chat.ROUNDS_MAX)


@router.get("/chat")
async def get_chat_settings():
    """Настройки чата для всех учёток: кругов с инструментами на ответ (`chat.tool_rounds`)."""
    return {"tool_rounds": chat.tool_rounds()}


@router.put("/chat")
async def put_chat_settings(body: ChatSettingsIn, admin: auth.User = Depends(auth.require_admin)):
    chat.set_tool_rounds(body.tool_rounds)
    log.info("администратор %d: кругов инструментов в чате — %d", admin.id, body.tool_rounds)
    return {"tool_rounds": chat.tool_rounds()}


# ---- знания: источник эмбеддингов и общие базы (knowledge.py) ----------------------

class KnowledgeAccessIn(BaseModel):
    groups: "list[int] | None" = Field(None, max_length=200)     # None — всем


@router.get("/knowledge")
async def get_knowledge():
    """Источник эмбеддингов (`settings.knowledge_source`; null — только BM25), признак «источник внешний и не
    используется: Cleaner обязателен» (`knowledge.source_off`) и общие базы с группами."""
    return {"source": knowledge.source(), "source_off": knowledge.source_off(), "bases": knowledge.shared_bases()}


@router.put("/knowledge")
async def put_knowledge(body: knowledge.SourceIn, admin: auth.User = Depends(auth.require_admin)):
    knowledge.set_source(body)
    log.info("администратор %d: источник знаний %s", admin.id, "задан" if body.connection_id else "снят")
    return await get_knowledge()


@router.post("/knowledge/bases", status_code=201)
async def create_shared_base(body: knowledge.BaseIn):
    return {**knowledge.create_base(None, body.name), "groups": []}


@router.delete("/knowledge/bases/{kb_id}", status_code=204)
async def delete_shared_base(kb_id: str):
    knowledge.delete_shared(kb_id)
    return Response(status_code=204)


@router.put("/knowledge/bases/{kb_id}/access")
async def put_shared_base_access(kb_id: str, body: KnowledgeAccessIn):
    return {"groups": knowledge.set_access(kb_id, body.groups)}


@router.post("/knowledge/bases/{kb_id}/documents", status_code=201)
async def post_shared_document(kb_id: str, request: Request):
    return await knowledge.add_document(None, kb_id, request)


@router.post("/knowledge/bases/{kb_id}/documents/{doc_id}/retry")
async def retry_shared_document(kb_id: str, doc_id: str):
    return knowledge.retry_document(None, kb_id, doc_id)


@router.delete("/knowledge/bases/{kb_id}/documents/{doc_id}", status_code=204)
async def delete_shared_document(kb_id: str, doc_id: str):
    knowledge.delete_shared_document(kb_id, doc_id)
    return Response(status_code=204)


def _allowlist_comments() -> dict[str, str]:
    row = state.DB.execute("SELECT value FROM settings WHERE key = 'allowlist_comments'").fetchone()
    return json.loads(row["value"]) if row else {}


@router.get("/allowlist")
async def get_allowlist():
    entries = upstream.allowlist()
    comments = _allowlist_comments()
    return {"entries": entries, "comments": {entry: comments[entry] for entry in entries if entry in comments}}


@router.put("/allowlist")
async def put_allowlist(body: Allowlist, admin: auth.User = Depends(auth.require_admin)):
    if body.expected_entries is not None and body.expected_entries != upstream.allowlist():
        raise HTTPException(409, {"code": "allowlist_changed", "message": "Список адресов изменился. Откройте раздел заново"})
    entries = []
    comments = {}
    supplied = _allowlist_comments() if body.comments is None else body.comments
    for text in body.entries:
        try:
            entry = upstream.parse_entry(text)
        except ValueError:
            raise HTTPException(422, {"code": "entry", "message": f"«{text[:100]}» — не IP:порт и не имя:порт"
                                                                  " (имя — только для https)"}) from None
        if entry not in entries:
            entries.append(entry)
            comment = supplied.get(entry, supplied.get(text, ""))
            if comment:
                comments[entry] = comment
    state.DB.execute("INSERT INTO settings(key, value) VALUES ('allowlist', ?), ('allowlist_comments', ?)"
                     " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (json.dumps(entries), json.dumps(comments)))
    log.info("администратор %d: список разрешённых адресов — %d записей", admin.id, len(entries))
    return {"entries": entries, "comments": comments}


# ---- подключения пользователя: те же действия, что в профиле, но для `uid` ------
# паспорт (проверка подключения, checks.py) панель не показывает и проверять не даёт

def _bare(conn: dict) -> dict:
    return {k: v for k, v in conn.items() if k != "passport"}


@router.get("/users/{uid}/connections")
async def list_user_connections(uid: int):
    _user_out(uid)
    return {"items": [connections.out(c, passport=False) for c in connections.list_for(uid)]}


@router.post("/users/{uid}/connections", status_code=201)
async def create_user_connection(uid: int, body: connections.ConnIn, admin: auth.User = Depends(auth.require_admin)):
    _user_out(uid)
    conn = _bare(connections.create(uid, body))
    log.info("администратор %d: пользователю %d добавлено подключение %d", admin.id, uid, conn["id"])
    return conn


@router.patch("/users/{uid}/connections/{conn_id}")
async def patch_user_connection(uid: int, conn_id: int, body: connections.ConnPatch,
                                admin: auth.User = Depends(auth.require_admin)):
    _user_out(uid)
    conn = _bare(connections.patch(uid, conn_id, body))
    log.info("администратор %d: у пользователя %d изменено подключение %d", admin.id, uid, conn_id)
    return conn


@router.delete("/users/{uid}/connections/{conn_id}", status_code=204)
async def delete_user_connection(uid: int, conn_id: int, admin: auth.User = Depends(auth.require_admin)):
    _user_out(uid)
    connections.delete(uid, conn_id)
    log.info("администратор %d: у пользователя %d удалено подключение %d", admin.id, uid, conn_id)
    return Response(status_code=204)


# ---- разделы пользователя: те же действия, что в настройках, но для `uid` ---------

@router.get("/users/{uid}/sections")
async def get_user_sections(uid: int):
    _user_out(uid)
    return sections.all_out(uid, passport=False)


@router.post("/users/{uid}/sections/{section}/links")
async def add_user_link(uid: int, section: str, body: sections.LinkIn, admin: auth.User = Depends(auth.require_admin)):
    _user_out(uid)
    sections.link(uid, section, body.connection_id)
    log.info("администратор %d: у пользователя %d изменены разделы", admin.id, uid)
    return sections.section_out(uid, section, passport=False)


@router.delete("/users/{uid}/sections/{section}/links/{conn_id}", status_code=204)
async def remove_user_link(uid: int, section: str, conn_id: int, admin: auth.User = Depends(auth.require_admin)):
    _user_out(uid)
    sections.unlink(uid, section, conn_id)
    log.info("администратор %d: у пользователя %d изменены разделы", admin.id, uid)
    return Response(status_code=204)


@router.put("/users/{uid}/sections/{section}/links/{conn_id}")
async def put_user_models(uid: int, section: str, conn_id: int, body: sections.ModelsIn,
                          admin: auth.User = Depends(auth.require_admin)):
    _user_out(uid)
    sections.set_models(uid, section, conn_id, body.models)
    log.info("администратор %d: у пользователя %d изменены разделы", admin.id, uid)
    return sections.section_out(uid, section, passport=False)


@router.put("/users/{uid}/sections/{section}/default")
async def put_user_default(uid: int, section: str, body: sections.DefaultIn, admin: auth.User = Depends(auth.require_admin)):
    _user_out(uid)
    sections.set_default(uid, section, body.connection_id, body.model)
    log.info("администратор %d: у пользователя %d изменены разделы", admin.id, uid)
    return sections.section_out(uid, section, passport=False)


@router.get("/users/{uid}/sections/{section}/links/{conn_id}/found")
async def get_user_found(uid: int, section: str, conn_id: int):
    _user_out(uid)
    return await sections.found(uid, section, conn_id)


# NULL owner is the shared scope. All routes inherit the admin dependency above.
@router.get("/shared/connections")
async def list_shared_connections():
    return {"items": [connections.out(conn, passport=False) for conn in connections.list_for(None)]}


@router.post("/shared/connections", status_code=201)
async def create_shared_connection(body: connections.ConnIn):
    return _bare(connections.create(None, body))


@router.patch("/shared/connections/{conn_id}")
async def patch_shared_connection(conn_id: int, body: connections.ConnPatch):
    return _bare(connections.patch(None, conn_id, body))


@router.delete("/shared/connections/{conn_id}", status_code=204)
async def delete_shared_connection(conn_id: int):
    connections.delete(None, conn_id)
    return Response(status_code=204)


@router.get("/shared/sections")
async def shared_sections():
    return sections.all_out(None, passport=False)


@router.post("/shared/sections/{section}/links")
async def add_shared_link(section: str, body: sections.LinkIn):
    sections.link(None, section, body.connection_id)
    return sections.section_out(None, section, passport=False)


@router.delete("/shared/sections/{section}/links/{conn_id}", status_code=204)
async def remove_shared_link(section: str, conn_id: int):
    sections.unlink(None, section, conn_id)
    return Response(status_code=204)


@router.put("/shared/sections/{section}/links/{conn_id}")
async def put_shared_models(section: str, conn_id: int, body: sections.ModelsIn):
    sections.set_models(None, section, conn_id, body.models)
    return sections.section_out(None, section, passport=False)


@router.put("/shared/sections/{section}/links/{conn_id}/model-options")
async def put_shared_model_options(section: str, conn_id: int, body: sections.ModelOptionsIn):
    sections.set_model_options(None, section, conn_id, body)
    return sections.section_out(None, section, passport=False)


@router.get("/shared/sections/{section}/links/{conn_id}/found")
async def get_shared_found(section: str, conn_id: int):
    return await sections.found(None, section, conn_id)


@router.get("/shared/mcp")
async def list_shared_mcp():
    return mcp_client.list_for(None)


@router.post("/shared/mcp", status_code=201)
async def create_shared_mcp(body: mcp_client.ServerIn):
    return mcp_client.create_for(None, body)


@router.get("/shared/mcp/{sid}")
async def get_shared_mcp(sid: int):
    return mcp_client.detail_for(None, sid)


@router.put("/shared/mcp/{sid}")
async def put_shared_mcp(sid: int, body: mcp_client.ServerIn):
    return mcp_client.update_for(None, sid, body)


@router.delete("/shared/mcp/{sid}", status_code=204)
async def delete_shared_mcp(sid: int):
    mcp_client.delete_for(None, sid)
    return Response(status_code=204)


@router.post("/shared/mcp/{sid}/check")
async def check_shared_mcp(sid: int, admin: auth.User = Depends(auth.require_admin)):
    return await mcp_client.check_for(None, sid, actor=admin.id)


class McpCatalogApproval(BaseModel):
    version: str = Field(pattern=r"^[0-9a-f]{64}$")


def _recheck_catalog_admin(request: Request) -> None:
    auth.recheck(request)
    auth.require_admin(request)


@router.get("/shared/mcp/{sid}/catalog-review")
async def get_mcp_catalog_review(sid: int, request: Request, admin: auth.User = Depends(auth.require_admin)):
    return await mcp_client.review_catalog(sid, admin.id, recheck=lambda: _recheck_catalog_admin(request))


@router.put("/shared/mcp/{sid}/catalog-review")
async def approve_mcp_catalog(sid: int, body: McpCatalogApproval, request: Request,
                              admin: auth.User = Depends(auth.require_admin)):
    return await mcp_client.review_catalog(sid, admin.id, body.version, recheck=lambda: _recheck_catalog_admin(request))


# ---- группы доступа к общему (access.py): журнал — только id и числа --------------------

class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class MembersIn(BaseModel):
    user_ids: list[int] = Field(max_length=1000)


class AccessIn(BaseModel):
    groups: list[int] | None = Field(max_length=1000)      # null — все пользователи; [] — только администраторам


class McpAccessIn(AccessIn):
    tools: dict[str, list[int]] = Field(max_length=256)    # полный набор правил инструментов


@router.get("/groups")
async def list_groups():
    return {"items": access.groups()}


@router.post("/groups", status_code=201)
async def create_group(body: GroupIn):
    return access.create_group(body.name)


@router.patch("/groups/{gid}")
async def rename_group(gid: int, body: GroupIn):
    return access.rename_group(gid, body.name)


@router.delete("/groups/{gid}", status_code=204)
async def delete_group(gid: int):
    access.delete_group(gid)
    return Response(status_code=204)


@router.put("/groups/{gid}/members")
async def put_group_members(gid: int, body: MembersIn):
    return access.set_members(gid, body.user_ids)


def _connection_access(cid: int) -> dict:
    return {"groups": access.rule("connection", cid)}


def _mcp_access(sid: int) -> dict:
    return {"groups": access.rule("mcp", sid), "tools": access.tool_rules(sid)}


@router.get("/shared/connections/{cid}/access")
async def get_connection_access(cid: int):
    connections.get(None, cid, own=True)
    return _connection_access(cid)


@router.put("/shared/connections/{cid}/access")
async def put_connection_access(cid: int, body: AccessIn):
    access.set_rule("connection", cid, body.groups)
    return _connection_access(cid)


@router.get("/shared/mcp/{sid}/access")
async def get_mcp_access(sid: int):
    mcp_client.row(None, sid, own=True)
    return _mcp_access(sid)


@router.put("/shared/mcp/{sid}/access")
async def put_mcp_access(sid: int, body: McpAccessIn):
    # имя инструмента — как у MCP; неизвестное серверу сейчас допускается: инструмент мог временно пропасть
    if any(not mcp_client.NAME.fullmatch(tool) for tool in body.tools):
        raise HTTPException(422, {"code": "tool", "message": "неверное имя инструмента MCP"})
    with sections.transaction():                                   # доступ к серверу и инструментам — вместе
        access.set_rule("mcp", sid, body.groups)
        access.set_tool_rules(sid, body.tools)
    return _mcp_access(sid)


# ---- профиль общего подключения (profiles.py): текст и параметры видит только администратор ----

@router.get("/shared/connections/{cid}/profile")
async def get_shared_profile(cid: int):
    return profiles.get(None, cid)


@router.put("/shared/connections/{cid}/profile")
async def put_shared_profile(cid: int, body: profiles.ProfileIn):
    return profiles.put(None, cid, body)


# ---- умолчания ролей диалога (roles.py): меняют только посев новых учёток и «Добавить умолчания» ----------

@router.get("/roles")
async def list_role_defaults(lang: "roles.Lang | None" = Query(None)):
    return {"items": roles.defaults(lang)}


@router.post("/roles", status_code=201)
async def create_role_default(request: Request):
    body = await roles.read(request, roles.DefaultIn)
    return roles.create_default(body.lang, body.name, body.text)


@router.patch("/roles/{did}")
async def patch_role_default(did: int, request: Request):
    body = await roles.read(request, roles.RolePatch)
    return roles.update_default(did, body.name, body.text)


@router.delete("/roles/{did}", status_code=204)
async def delete_role_default(did: int):
    roles.delete_default(did)
    return Response(status_code=204)


# ---- умолчания навыков (skills.py): меняют только посев новых учёток и «Добавить умолчания» ----------------

@router.get("/skills")
async def list_skill_defaults(lang: "skills.Lang | None" = Query(None)):
    return {"items": skills.defaults(lang)}


@router.post("/skills", status_code=201)
async def create_skill_default(request: Request):
    return skills.create_default(await skills.read(request, skills.DefaultIn))


@router.put("/skills/{did}")
async def put_skill_default(did: int, request: Request):
    return skills.update_default(did, await skills.read(request, skills.SkillIn))


@router.delete("/skills/{did}", status_code=204)
async def delete_skill_default(did: int):
    skills.delete_default(did)
    return Response(status_code=204)


# ---- политика инструментов общего MCP (mcp_tool_policy): сильнее подсказок сервера ----------------------

class ToolPolicyIn(BaseModel):
    open_world: bool | None = None                         # «интернет»: null — как у сервера
    confirm: Literal["never", "always"] | None = None      # «подтверждение»: null — как у сервера


class McpPolicyIn(BaseModel):
    tools: dict[str, ToolPolicyIn] = Field(max_length=256)  # полный набор


def _mcp_policy(sid: int) -> dict:
    return {"tools": {tool: {"open_world": None if r["open_world"] is None else bool(r["open_world"]),
                             "confirm": None if r["confirm"] is None else "never" if r["confirm"] == "never"
                             else "always"}
                      for tool, r in sorted(mcp_sources.policy(sid).items())}}


@router.get("/shared/mcp/{sid}/policy")
async def get_mcp_policy(sid: int):
    mcp_client.row(None, sid, own=True)
    return _mcp_policy(sid)


@router.put("/shared/mcp/{sid}/policy")
async def put_mcp_policy(sid: int, body: McpPolicyIn):
    mcp_client.row(None, sid, own=True)
    if any(not mcp_client.NAME.fullmatch(tool) for tool in body.tools):
        raise HTTPException(422, {"code": "tool", "message": "неверное имя инструмента MCP"})
    rows = [(sid, tool, None if rule.open_world is None else int(rule.open_world),
             {"never": "never", "always": "true"}.get(rule.confirm))
            for tool, rule in body.tools.items() if rule.open_world is not None or rule.confirm is not None]
    with sections.transaction():
        state.DB.execute("DELETE FROM mcp_tool_policy WHERE server_id = ?", (sid,))
        state.DB.executemany("INSERT INTO mcp_tool_policy(server_id, tool, open_world, confirm) VALUES (?, ?, ?, ?)",
                             rows)
    log.info("mcp %d: политика инструментов, правил %d", sid, len(rows))
    return _mcp_policy(sid)
