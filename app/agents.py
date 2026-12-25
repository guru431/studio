"""Компьютеры с мостом Claude Code: привязка и учёт (спека 2026-10-28-studio-claude-code-design, 6.1, 6.2, 6.4;
протокол docs/superpowers/specs/2026-10-28-studio-code-bridge-protocol.md, §1).

- Привязка — `POST /api/agent/enroll {login, password, name[, code]}` без сессии (`auth.OPEN_API`): учётка студии —
  право подключать компьютеры, поэтому логин и пароль проверяет `auth.check_password` — тем же путём, с теми
  же паузами и общим счётом неудач, что и `/login`; второй фактор — код приложения-аутентификатора (`totp.verify`) или,
  без него, код из письма — в поле `code`. Ключ устройства — случайный, в ответе один раз, в базе —
  только `security.digest` (как сессия). Смена пароля его не гасит; отзыв — `DELETE /api/agents/<id>` из
  студии или `DELETE /api/agent/enroll` самим мостом (ключ — заголовком `Authorization`; «Отключиться» в окне
  моста); канал на связи закрывается 4401 (`bridge.drop`). «На связи», модели и усилия — из канала (`bridge.LINKS`).
- Перенос на новый компьютер — `POST /api/agents/<id>/replace {new_id, password}` (`replace`): новая привязка
  наследует id, имя, доступы, зеркала и вкладки прежней, прежний ключ отозван.
- Установщик моста — `GET /api/agent/download` (только вошедшим): `AGENT_SETUP` рядом с кодом кладёт выкладка
  (`deploy/deploy.sh` собирает EXE и ZIP из одного HEAD); секретов в них нет.
  Для терминала Linux вошедшая сессия выдаёт короткоживущий пропуск только на этот установщик.
  `GET /api/agent/package` — ZIP самому мосту по действующему ключу устройства активной учётки.
- Компьютеры и история подключений — только свои: чужой id — 404. История только добавляется (`bridge.record`)
  и только читается: ни DELETE, ни «Удалить всю историю».
- Журнал — id и коды: ни ключа, ни логина и пароля, ни имени компьютера.
"""
import asyncio
import json
import logging
import re
import shlex
import unicodedata
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from cryptography.fernet import InvalidToken
from pydantic import BaseModel, Field

import auth
import agent_release
import bridge
import clock
import email_accounts
import lock_policy
import security
import project_access
import security_log
import state
import studio_cli
import totp

log = logging.getLogger("studio")
router = APIRouter()

NAME_MAX = 64
EVENTS_PAGE = 50
#: видов в фильтре `kinds` истории подключений — не больше
EVENT_KINDS_MAX = 20
#: архив моста — `<корень кода>/agent/studio-agent.zip`, рядом с `app/` (кладёт выкладка; тесты подменяют)
AGENT_ZIP = Path(__file__).resolve().parent.parent / "agent" / "studio-agent.zip"
AGENT_SETUP = AGENT_ZIP.with_name("studio-agent-setup.exe")
AGENT_MACOS = AGENT_ZIP.with_name("studio-agent-setup.pkg")
AGENT_LINUX = AGENT_ZIP.with_name("studio-agent-setup.sh")
AGENT_ANTIGRAVITY = AGENT_ZIP.with_name("studio-agent-agy.exe")
INSTALL_TTL = 10 * 60
LINUX_INSTALL_PATH = "/api/agent/linux-installer"
FOREIGN = "запрос пришёл с чужого сайта"


def _refuse(ip: str, status: int, code: str, message: str, what: str = "привязка") -> HTTPException:
    log.warning("%s с %s: %s", what, ip, code)
    return HTTPException(status, {"code": code, "message": message})


def _device_key(request):
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer ") or not 0 < len(header[7:]) <= 256:
        return None
    return security.digest(header[7:])


def _device(request):
    return state.DB.execute("SELECT a.id, a.user_id, a.platform, a.key_hash FROM agents a JOIN users u ON u.id = a.user_id"
                            " WHERE a.key_hash = ? AND NOT u.disabled", (_device_key(request),)).fetchone()


@router.get("/api/agent/rotate")
async def enrolled_device(request: Request):
    ip = auth.client_ip(request)
    if auth.foreign_origin(request):
        raise _refuse(ip, 403, "origin", FOREIGN)
    row = _device(request)
    if row is None:
        raise _refuse(ip, 401, "key", "ключ компьютера не принят", "проверка ключа")
    return JSONResponse({"agent_id": row["id"]}, headers={"Cache-Control": "no-store"})


@router.post("/api/agent/enroll")
@router.post("/api/agent/rotate")
async def enroll(request: Request):
    ip = auth.client_ip(request)
    if auth.foreign_origin(request):
        raise _refuse(ip, 403, "origin", FOREIGN)
    body = await auth.small_body(request, auth.LOGIN_BODY_MAX)
    if body is None:
        raise _refuse(ip, 413, "too_long", "слишком длинный запрос")
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    fields = [data.get(k, "") for k in ("login", "password", "name")] if isinstance(data, dict) else None
    if fields is None or not all(isinstance(v, str) for v in fields):
        raise _refuse(ip, 422, "invalid", "неверные данные запроса")
    name, password, agent_name = auth.identity_name(fields[0].strip().lower()), fields[1], fields[2].strip()
    code = data.get("code", "")
    if not isinstance(code, str) or len(code) > 32:
        raise _refuse(ip, 422, "invalid", "неверный код входа")
    if not 1 <= len(agent_name) <= NAME_MAX or any(unicodedata.category(c).startswith("C") for c in agent_name):
        raise _refuse(ip, 422, "name", "имя компьютера — от 1 до 64 знаков без управляющих")
    next_hash = data.get("rotate_to")
    device = None
    if request.url.path == "/api/agent/rotate":
        if not isinstance(next_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", next_hash):
            raise _refuse(ip, 422, "invalid", "неверный отпечаток ключа")
        device = _device(request)
        if device is None or device["platform"] not in (None, "linux") or device["key_hash"] == next_hash:
            raise _refuse(ip, 401, "key", "ключ компьютера не принят", "замена ключа")
    if auth.locked(name, ip):
        raise _refuse(ip, 429, "locked", "слишком много попыток — подождите 15 минут")
    uid = await auth.check_password(name, password, ip, source="bridge")
    if uid is None:
        raise _refuse(ip, 401, "login", "неверный логин или пароль")
    if device is not None and device["user_id"] != uid:
        raise _refuse(ip, 401, "key", "ключ компьютера не принят", "замена ключа")
    if not email_accounts.has_email(uid):
        raise _refuse(ip, 428, "email_required", "Сначала подтвердите почту в браузере Студии")
    if totp.enabled(uid):                # приложение-аутентификатор — вместо письма, как у входа
        if not code:
            raise HTTPException(428, {"code": "totp_code",
                                      "message": "Введите код приложения-аутентификатора и повторите пароль"})
        if not totp.verify(uid, code, "bridge", ip):
            raise _refuse(ip, 400, "wrong_code", "Неверный код приложения-аутентификатора")
    elif state.DB.execute("SELECT email_codes FROM users WHERE id=?", (uid,)).fetchone()[0]:
        if not code:
            await email_accounts.login_code(uid, request, "", "bridge")
            raise HTTPException(428, {"code": "email_code", "message": "Введите код из письма и повторите пароль"})
        email_accounts.bridge_code(uid, code, ip=ip)
    if device is not None:
        aid = device["id"]
        if aid in bridge.LINKS:
            raise _refuse(ip, 409, "device_online", "Остановите мост перед заменой ключа", "замена ключа")
        row = state.DB.execute("UPDATE agents SET key_hash = ? WHERE id = ? AND key_hash = ? AND user_id = ?"
                               " AND EXISTS (SELECT 1 FROM users WHERE id = ? AND NOT disabled)"
                               " AND NOT EXISTS (SELECT 1 FROM agents WHERE key_hash = ?) RETURNING id",
                               (next_hash, aid, device["key_hash"], uid, uid, next_hash)).fetchone()
        if row is None:
            raise _refuse(ip, 409, "changed", "ключ изменился. Проверьте привязку и повторите", "замена ключа")
        security_log.record(uid, "agent_key_rotate", device="мост", ip=ip)
        log.info("компьютер %d: ключ заменён", aid)
        return JSONResponse({"agent_id": aid}, headers={"Cache-Control": "no-store"})
    # без await после сверки учётки: ключ получает проверенная живая учётка
    key = security.new_token()
    agent_id = state.DB.execute("INSERT INTO agents(user_id, name, key_hash, created) VALUES (?, ?, ?, ?)",
                                (uid, agent_name, security.digest(key), clock.NOW())).lastrowid
    bridge.record(uid, agent_id, agent_name, "enroll", ip=ip)
    log.info("пользователь %d: компьютер %d привязан", uid, agent_id)
    return JSONResponse({"agent_id": agent_id, "device_key": key, "login": name}, status_code=201,
                        headers={"Cache-Control": "no-store"})


@router.delete("/api/agent/enroll")
async def unenroll(request: Request):
    """Отвязка самим мостом («Отключиться»): ключ устройства — заголовком, как у канала; учётка может быть и
    отключённой — забыть компьютер мост вправе. Дальше — как отзыв из студии: строка прочь, событие `revoke`
    (устройство — «мост»), канал на связи — 4401."""
    ip = auth.client_ip(request)
    if auth.foreign_origin(request):
        raise _refuse(ip, 403, "origin", FOREIGN, "отвязка")
    header = request.headers.get("authorization", "")
    row = None
    if header.startswith("Bearer ") and len(header) > len("Bearer "):
        row = state.DB.execute("DELETE FROM agents WHERE key_hash = ? RETURNING id, user_id, name",
                               (security.digest(header[len("Bearer "):]),)).fetchone()
    if row is None:
        raise _refuse(ip, 401, "key", "ключ компьютера не принят", "отвязка")
    bridge.record(row["user_id"], row["id"], row["name"], "revoke", device="мост", ip=ip)
    log.info("компьютер %d: отвязан мостом", row["id"])
    await bridge.drop(row["id"])
    return Response(status_code=204)


@router.get("/api/agent/download")
async def download(request: Request):
    """Установщик выбранной платформы доступен только вошедшим."""
    platform = request.query_params.get("platform", "windows")
    if platform == "android":
        return await _apk()
    package = {"windows": AGENT_SETUP, "macos": AGENT_MACOS, "linux": AGENT_LINUX}.get(platform)
    if package is None:
        raise HTTPException(400, {"code": "invalid", "message": "неизвестная платформа"})
    response = _installer_file(package)
    log.info("пользователь %d: скачан мост", request.state.user.id)
    return response


@router.get("/api/agent/android-release")
async def android_release():
    return {"android_release": await asyncio.to_thread(agent_release.android)}


async def _apk():
    published = await asyncio.to_thread(agent_release.android_package)
    if not published:
        raise HTTPException(404, {"code": "no_agent", "message": "Нет проверенного выпуска для Android"})
    package, _ = published
    return FileResponse(package, media_type="application/vnd.android.package-archive",
                        filename=agent_release.APK.name, headers={"Cache-Control": "no-store"})


def _installer_file(package: Path) -> FileResponse:
    if not package.is_file():
        raise HTTPException(404, {"code": "no_agent",
                                  "message": "установщика моста нет на сервере — его кладёт выкладка студии"})
    return FileResponse(package, media_type="application/octet-stream",
                        filename=package.name,
                        headers={"Cache-Control": "private, no-cache"})


@router.post("/api/agents/linux-install")
async def linux_install_command(request: Request):
    issued = clock.NOW()
    ticket = security.encrypt(json.dumps(["linux-install", request.state.digest, issued])).decode("ascii")
    url = shlex.quote(state.CFG.origin.rstrip("/") + LINUX_INSTALL_PATH)
    command = ('(f=$(mktemp) && trap \'rm -f -- "$f"\' EXIT && '
               f'printf \'%s\\n\' \'Authorization: Bearer {ticket}\' | curl -fsS -H @- -o "$f" {url} && sh "$f")')
    return {"command": command}


@router.get(LINUX_INSTALL_PATH)
async def linux_install_download(request: Request):
    """Пропуск привязан к выдавшей сессии. В заголовке запроса нет cookie или ключа устройства."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    now = clock.NOW()
    try:
        if scheme.lower() != "bearer" or not token or len(token) > 512:
            raise ValueError
        purpose, digest, issued = json.loads(security.decrypt(token.encode()))
        if purpose != "linux-install" or not 0 <= now - issued < INSTALL_TTL:
            raise ValueError
        row = state.DB.execute("SELECT s.user_id FROM sessions s JOIN users u ON u.id=s.user_id"
                               " WHERE s.digest=? AND s.expires>? AND u.disabled=0", (digest, now)).fetchone()
        if row is None or not email_accounts.has_email(row["user_id"]) or lock_policy.locked(digest, "code"):
            raise ValueError
    except (InvalidToken, TypeError, ValueError):
        raise HTTPException(401, {"code": "install_ticket", "message": "получите новую команду установки в Студии"},
                            headers={"Cache-Control": "no-store"}) from None
    if auth.foreign_origin(request):
        raise HTTPException(403, {"code": "origin", "message": FOREIGN})
    response = _installer_file(AGENT_LINUX)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/api/agents")
async def list_agents(request: Request, refresh: bool = False):
    release = await asyncio.to_thread(agent_release.release, AGENT_ZIP)
    apk = await asyncio.to_thread(agent_release.android)
    project_access.expire()        # компьютер с одной истёкшей выдачей участнику уже не виден
    rows = list(state.DB.execute("SELECT id, user_id, name, has_pin, cc_version, projects_root, created, last_seen, platform FROM agents"
                            " WHERE user_id = ? OR id IN (SELECT m.agent_id FROM project_members m"
                            " JOIN agents a ON a.id = m.agent_id JOIN users u ON u.id = a.user_id"
                            " WHERE m.user_id = ? AND u.disabled = 0) ORDER BY created, id",
                            (request.state.user.id, request.state.user.id)))
    if refresh:
        from claude_code import _session_open

        await asyncio.gather(*(_refresh_catalog(request, link, engine) for row in rows
            if row["user_id"] == request.state.user.id and (link := bridge.LINKS.get(row["id"])) is not None
            for engine in ("claude", "codex", "deepseek", *bridge.ACP_CATALOGS) if link.hello.get(engine + "_models")))
        if not _session_open(request.state.digest):
            raise HTTPException(409, {"code": "closed", "message": "Сеанс Студии закрыт"})
    items = []
    studio = studio_cli.catalog() if studio_cli.allowed(request.state.user.id) else None
    for r in rows:
        if r["platform"] == "android" and r["user_id"] != request.state.user.id:
            continue
        link = bridge.LINKS.get(r["id"])
        hello = link.hello if link is not None else {}
        items.append({"id": r["id"], "name": r["name"], "online": link is not None, "has_pin": bool(r["has_pin"]),
                      "agent_version": hello.get("agent_version"), "platform": hello.get("platform") or r["platform"], "agent_update": hello.get("agent_update", False),
                      "agent_update_cancel": hello.get("agent_update_cancel", False),
                      "latest_version": release["version"] if release else None,
                      "cc_version": r["cc_version"], "projects_root": r["projects_root"], "created": r["created"],
                      **({"claude_installed": hello["claude_installed"]} if "claude_installed" in hello else {}),
                      "last_seen": r["last_seen"], "models": hello.get("models", []),
                      "efforts": hello.get("efforts", []), "images": hello.get("images", False),
                      "chat_state": hello.get("chat_state", False), "defaults": hello.get("defaults", {}),
                      "mcp": hello.get("mcp", False),
                      "chat_control": hello.get("chat_control", False),
                      "attachments": hello.get("attachments", False),
                      "large_attachments": hello.get("large_attachments", False),
                      "project_activity": hello.get("project_activity", False),
                      "project_summary": hello.get("project_summary", False),
                      "metadata_cache": hello.get("metadata_cache", False),
                      "visualizations": hello.get("visualizations", False),
                      "visualization_images": hello.get("visualization_images", False),
                      "history_images": hello.get("history_images", False),
                      "codex_prompt_revert": r["user_id"] == request.state.user.id and hello.get("codex_prompt_revert", False),
                      "computer_info": hello.get("computer_info", False),
                      "software_versions": hello.get("software_versions", False),
                      "software_update_all": hello.get("software_update_all", False),
                      "software_installations": hello.get("software_installations", False),
                      "self_check": hello.get("self_check", False), "agent_log": hello.get("agent_log", False),
                      "desktop": hello.get("desktop", False),
                      "terminal": hello.get("platform") == "linux" and hello.get("terminal") is True,
                      "file_stats": hello.get("file_stats", False),
                      "file_operations": hello.get("file_operations", False),
                      "file_suggestions": hello.get("file_suggestions", False),
                      "file_upload": hello.get("file_upload", False),
                      "file_search": hello.get("file_search", False),
                      "skills": hello.get("skills", False),
                      "chat_search": hello.get("chat_search", False),
                      "queue_edit": hello.get("queue_edit", False),
                      "unsent_recovery": hello.get("unsent_recovery", False),
                      "chat_fork": hello.get("chat_fork", False),
                      "subagents": hello.get("subagents", False),
                      "worktrees": hello.get("worktrees", False),
                      "project_create": hello.get("project_create", False),
                      "project_mirror": hello.get("project_mirror", False),
                      "subscription_usage": hello.get("subscription_usage", False),
                      "usage_reset": hello.get("usage_reset", False),
                      "claude_usage_reset": hello.get("claude_usage_reset", False),
                      "opencode_usage": hello.get("opencode_usage", False),
                      "opencode_features": hello.get("opencode_features", False),
                      "deepseek_usage": hello.get("deepseek_usage", False),
                      **({"antigravity_usage": True} if hello.get("antigravity_usage") else {}),
                      "answer_takeover": hello.get("answer_takeover", False),
                      "chat_manage": hello.get("chat_manage", False),
                      "limits": bridge.turn_limits(hello),
                      **{engine: hello[engine] for engine in ("codex", "deepseek", *bridge.ACP_CATALOGS) if engine in hello}})
        items[-1]["project_sharing"] = hello.get("project_sharing", False)
        if studio and hello.get("studio") is True and studio_cli.allowed(r["user_id"]):
            items[-1]["studio"] = studio
        if r["platform"] == "android":
            items[-1].update(latest_version=apk["version"] if apk else None,
                             desktop_touch=hello.get("desktop_touch", False), studio_runtime="android")
        elif studio and "studio_install" in hello and r["user_id"] == request.state.user.id:
            items[-1]["studio_install"] = hello["studio_install"]
            if link.studio_warning:
                items[-1]["studio_warning"] = link.studio_warning
            elif link.studio_verified:
                items[-1]["studio_verified"] = link.studio_verified
        if r["user_id"] != request.state.user.id:
            items[-1].update(shared=True, projects_root="", has_pin=False, agent_update=False, agent_update_cancel=False,
                             computer_info=False, software_versions=False, self_check=False, agent_log=False, desktop=False, terminal=False, subscription_usage=False, usage_reset=False, claude_usage_reset=False, opencode_usage=False, deepseek_usage=False, worktrees=False, project_create=False, chat_manage=False)
            items[-1].pop("antigravity_usage", None)
            if isinstance(items[-1].get("deepseek"), dict):  # сводка наложения — настройки компьютера владельца
                items[-1]["deepseek"] = {k: v for k, v in items[-1]["deepseek"].items() if k != "settings"}
    return {"items": items, **({"studio": studio} if studio else {}), **({"android_release": apk} if apk else {})}


async def _refresh_catalog(request: Request, link: bridge.Link, engine: str) -> None:
    """Обновление страницы: не открывает PIN, не продлевает его срок и не заменяет канал."""
    from claude_code import ask

    try:
        data = await ask(request, link.agent_id, "models", engine=engine, quiet=True, passive=True)
        if engine == "claude":  # мост ≥ 0.47.0 (`claude_models`): набор и усилия — те же поля, что в `hello`
            found = data.get("claude")
            parsed = bridge.parse_hello({**link.hello, "t": "hello", "v": 1, "models": found.get("models"),
                                         "efforts": found.get("efforts")} if isinstance(found, dict) else None)
            catalog = {"models": parsed["models"], "efforts": parsed["efforts"]}
            if catalog["models"] and "claude_installed" in parsed:
                catalog["claude_installed"] = True
        elif engine == "antigravity" and engine in data and data[engine] is None:
            catalog = None
        else:
            catalog = bridge.parse_hello({**link.hello, "t": "hello", "v": 1, engine: data.get(engine)}).get(engine)
    except (HTTPException, bridge.ProtocolError):
        return  # закрытый/старый мост или сбой: прежний каталог остаётся доступен
    if bridge.LINKS.get(link.agent_id) is link:
        if engine == "claude":
            link.hello.update(catalog)
        elif catalog is None:
            link.hello.pop(engine, None)
        else:
            link.hello[engine] = catalog


@router.get("/api/agent/package")
async def update_package(request: Request):
    """Загрузка самим мостом: только действующий ключ устройства активной учётки."""
    row = _device(request)
    if row is None:
        raise HTTPException(401, {"code": "key", "message": "ключ компьютера не принят"})
    if auth.foreign_origin(request):
        raise HTTPException(403, {"code": "origin", "message": FOREIGN})
    platform = request.query_params.get("platform", "zip")
    if platform == "android":
        if row["platform"] != "android":
            raise HTTPException(403, {"code": "platform", "message": "Требуется ключ телефона"})
        return await _apk()
    package = {"zip": AGENT_ZIP, "macos": AGENT_MACOS, "antigravity": AGENT_ANTIGRAVITY}.get(platform)
    if package is None:
        raise HTTPException(422, {"code": "platform", "message": "неизвестный формат обновления"})
    if not package.is_file():
        raise HTTPException(404, {"code": "no_agent", "message": "архива моста нет на сервере"})
    return FileResponse(package, media_type="application/zip" if platform == "zip" else "application/octet-stream",
                        headers={"Cache-Control": "no-store"})


@router.get("/api/agents/events")
async def list_events(request: Request, before: int | None = None, kinds: str | None = None):
    """`kinds` — виды через запятую («Важное» страницы — всё, кроме `online`/`offline`): страницы фильтра идут
    по тем же `next`, что и полная история."""
    where, args = ("", ()) if before is None else (" AND id < ?", (before,))
    if kinds is not None:
        wanted = kinds.split(",")
        if not 0 < len(wanted) <= EVENT_KINDS_MAX or not all(re.fullmatch(r"[a-z_]{1,32}", k) for k in wanted):
            raise HTTPException(422, {"code": "kinds", "message": "неверный список видов событий"})
        where += f" AND kind IN ({','.join('?' * len(wanted))})"
        args += tuple(wanted)
    rows = state.DB.execute("SELECT id, created, kind, agent_id, agent_name, device, ip FROM agent_events"
                            f" WHERE user_id = ?{where} ORDER BY id DESC LIMIT ?",
                            (request.state.user.id, *args, EVENTS_PAGE)).fetchall()
    items = [dict(r) for r in rows]
    return {"items": items, "next": items[-1]["id"] if len(items) == EVENTS_PAGE else None}


@router.delete("/api/agents/{aid}")
async def revoke(request: Request, aid: int):
    uid = request.state.user.id
    row = state.DB.execute("DELETE FROM agents WHERE id = ? AND user_id = ? RETURNING name", (aid, uid)).fetchone()
    if row is None:
        raise HTTPException(404, {"code": "not_found", "message": "нет такого компьютера"})
    bridge.record(uid, aid, row["name"], "revoke", device=bridge.device(request), ip=auth.client_ip(request))
    log.info("пользователь %d: компьютер %d отозван", uid, aid)
    await bridge.drop(aid)
    return Response(status_code=204)


class Replace(BaseModel):
    new_id: int
    password: str = Field(max_length=1024)


REPLACE_ROW = "SELECT id, name, key_hash, has_pin, projects_root, cc_version, last_seen, platform FROM agents" \
              " WHERE id = ? AND user_id = ?"


def _own_pair(uid: int, aid: int, new_id: int) -> None:
    if new_id == aid:
        raise HTTPException(422, {"code": "same", "message": "выберите новый компьютер"})
    rows = [state.DB.execute(REPLACE_ROW, (i, uid)).fetchone() for i in (aid, new_id)]
    if None in rows:
        raise HTTPException(404, {"code": "not_found", "message": "нет такого компьютера"})
    if any(row["platform"] == "android" for row in rows):
        raise HTTPException(409, {"code": "unsupported", "message": "Привязку телефона нельзя переносить"})


@router.get("/api/agents/{aid}/replace")
async def replace_losses(request: Request, aid: int, new_id: int):
    """Что уйдёт каскадом со строкой нового компьютера при `replace` — для окна подтверждения: действующие выдачи
    участникам, его копии в группах зеркал и действующие ссылки «Поделиться» на его чаты."""
    _own_pair(request.state.user.id, aid, new_id)
    now = clock.NOW()
    count = lambda sql, *args: state.DB.execute(sql, args).fetchone()[0]    # noqa: E731
    tabs = sum(count(f"SELECT coalesce(sum(json_array_length(tabs)),0) FROM {table} WHERE agent_id=? AND json_valid(tabs)", new_id)
               for table in ("code_tabs", "code_member_tabs"))
    return {"tabs": tabs, "marks": count("SELECT count(*) FROM code_chats WHERE agent_id=?", new_id),
            "members": count("SELECT COUNT(*) FROM project_members WHERE agent_id = ?"
                             " AND (expires IS NULL OR expires > ?)", new_id, now),
            "mirrors": count("SELECT COUNT(*) FROM mirror_copies WHERE agent = ?", new_id),
            "shares": count("SELECT COUNT(*) FROM chat_shares WHERE agent_id = ?"
                            " AND (expires IS NULL OR expires > ?)", new_id, now)}


@router.post("/api/agents/{aid}/replace")
async def replace(request: Request, aid: int, body: Replace):
    """«Заменить компьютер»: ключ своего нового компьютера `new_id` (уже привязанного) переходит к прежнему `aid`.
    У `aid` остаются id, имя, выдачи участников (с ролью и сроком), зеркала, вкладки и отметки чатов — всё, что
    ссылается на id (у копий зеркал — без «после хода» и прежних состояний пар); прежний ключ отозван (канал
    прежнего моста — 4401). Строка нового уходит вместе со своими вкладками, отметками, выдачами, копиями зеркал и
    ссылками (окно называет их числами — `replace_losses`), место учётки на нём переходит к `aid`; канал нового —
    1012: мост переподключится тем же ключом и придёт как `aid` (имя — из `welcome`). Пароль —
    `auth.confirm_password`. Шага схемы нет."""
    uid = request.state.user.id
    _own_pair(uid, aid, body.new_id)
    await auth.confirm_password(uid, body.password, "замена компьютера", digest=request.state.digest)
    state.DB.execute("BEGIN IMMEDIATE")      # после await — строки заново: их могли отозвать
    try:
        _own_pair(uid, aid, body.new_id)
        old, new = (state.DB.execute(REPLACE_ROW, (i, uid)).fetchone() for i in (aid, body.new_id))
        if old is None or new is None:
            raise HTTPException(404, {"code": "not_found", "message": "нет такого компьютера"})
        for column in ("panel_id", "agent_id"):                                   # имена — из кода
            state.DB.execute(f"UPDATE code_place SET {column} = ? WHERE {column} = ?", (aid, new["id"]))
        state.DB.execute("DELETE FROM agents WHERE id = ?", (new["id"],))        # key_hash UNIQUE — сперва прочь
        state.DB.execute("UPDATE agents SET key_hash = ?, has_pin = ?, projects_root = ?, cc_version = ?,"
                         " last_seen = ?, platform = COALESCE(?, platform) WHERE id = ?",
                         (new["key_hash"], new["has_pin"], new["projects_root"], new["cc_version"],
                          new["last_seen"], new["platform"], aid))
        # копии зеркал `aid` описывают файлы прежней машины: без «после хода», накопленного и состояний пар первая
        # сверка с новой машиной видит каждое различие как конфликт, а не обновление (как после смены ключа)
        copies = "SELECT id FROM mirror_copies WHERE agent = ?"
        state.DB.execute(f"UPDATE mirror_pairs SET state_a = NULL, state_b = NULL, synced = NULL"
                         f" WHERE a IN ({copies}) OR b IN ({copies})", (aid, aid))
        state.DB.execute("UPDATE mirror_copies SET auto = 0, held = NULL, file_revisions = NULL WHERE agent = ?", (aid,))
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    device, ip = bridge.device(request), auth.client_ip(request)
    bridge.record(uid, new["id"], new["name"], "revoke", device=device, ip=ip)
    bridge.record(uid, aid, old["name"], "revoke", device=device, ip=ip)    # прежний ключ
    bridge.record(uid, aid, old["name"], "enroll", device=device, ip=ip)    # ключ нового компьютера
    security_log.record(uid, "agent_replace", digest=request.state.digest, ip=ip)
    log.info("пользователь %d: компьютер %d заменён компьютером %d", uid, aid, new["id"])
    await bridge.drop(aid)
    await bridge.drop(new["id"], bridge.CLOSE_RESTART)
    return {"id": aid}
