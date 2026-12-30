"""Сессии учётки, аварийный выход и журнал безопасности владельца (IDEAS 2026-11-09 «Сессии учётки»).

- `GET /api/me/sessions` — живые сессии учётки: признак (`security_log.handle`, не дайджест), когда создана,
  последняя активность (`sessions.active`, у прежних сессий — `seen`), тип, браузер, ОС, модель, имя и IP, push и
  ntfy этого устройства, текущая ли. Сессии, заведённые прежним кодом (откат), — без даты и вида: NULL.
- `DELETE /api/me/sessions/<признак>` — завершить другую сессию (текущую — обычный «Выйти», 409 `current`).
  Строка уходит, а с ней каскадом push и ntfy устройства; потоки «Агентов» этой сессии получают `closed`, мостам —
  `close` её признака (`bridge.forget`): следующий её запрос — 401, уведомления ей больше не идут.
- `PATCH /api/me/sessions/<признак> {label}` — назвать свою живую сессию (до 80 символов); пустое имя — сброс.
- `POST /api/me/emergency {password, agents}` — аварийный выход с паролем учётки: все сессии (и текущая), все
  ссылки «Поделиться» (и на чаты её компьютеров), доступы участников к проектам её компьютеров (всегда, без
  галочки), push и ntfy всех устройств и прежний шаблон ntfy; `agents: true` — ещё и ключи компьютеров (как отзыв
  из настроек: `agent_events` `revoke`, канал — 4401). Ответ стирает cookie и HTTP-кэш.
- `GET /api/me/access` — все выдачи проектов компьютеров учётки (участник, компьютер, проект — имя от моста, если
  он на связи и открыт, иначе id; `missing` — папки уже нет) и все её ссылки «Поделиться» (срок, открытия, неверные
  PIN; куда перейти — `chat_id` или `computer_id`/`project`/`session_id`). `GET /api/me/access/shares/<id>/link` —
  адрес своей ссылки для «Копировать ссылку» (`no-store`). `DELETE /api/me/access/members/<компьютер>/<проект>/<участник>`
  и `DELETE /api/me/access/shares/<id>` — отозвать одну, без моста; `DELETE /api/me/access` — «Отозвать всё». `DELETE /api/me/access/shared/<компьютер>` —
  участник сам покидает совместные проекты чужого компьютера (`project_access.leave`).
- `GET /api/me/security-events?before=<id>` — журнал безопасности страницами, новые сверху; свёрнутые повторы
  неудач — `count` и время первой `first` (security_log.NOISY).
- Сброс пароля администратором (admin.py) ставит `users.password_reset`: `GET /api/me` отдаёт его владельцу, и
  студия после входа советует проверить сессии и сделать аварийный выход. `DELETE /api/me/password-reset` («Понятно»)
  и аварийный выход флаг снимают. Администратору флаг не виден.
- Все пути — под обычными guard и CSRF; частичная блокировка закрывает их, как управление защитой (lock_policy).
- Журнал службы — только id и числа.
"""
import logging
import re

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, StrictBool, field_validator

import auth
import bridge
import clock
import db
import email_accounts
import history
import lifecycle
import images
import media
import operations
import project_access
import chat_projects
import screenlock
import security
import security_log
import state
from http_json import JSONResponse
from studio_native import core, execute

EVENTS_PAGE = 50
HANDLE = re.compile(r"[0-9a-f]{16}")
#: сколько список доступов ждёт от моста имена проектов; не дождался — показывает id проекта
ACCESS_NAMES_SEC = 5

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/me")


class Emergency(BaseModel):
    password: str = Field(max_length=screenlock.PASSWORD_MAX)
    agents: StrictBool = False


class SessionLabel(BaseModel):
    label: str = Field(max_length=80)

    @field_validator("label")
    @classmethod
    def clean_label(cls, value: str) -> str:
        return core.session_label(value)


class DeleteAccount(BaseModel):
    login: str = Field(max_length=64)
    password: str = Field(max_length=screenlock.PASSWORD_MAX)


def keep_active_admin(uid: int) -> None:
    if core.account_last_admin(state.DB, uid):
        raise HTTPException(409, {"code": "last_admin", "message": "Нужен хотя бы один активный администратор."})


async def stop_disabled_user(uid: int) -> None:
    await lifecycle.disconnect(uid, disabled=True)
    await history.stop_user(uid)


async def delete_user_data(uid: int, *, allow_disabled: bool = False) -> int:
    operations.check(uid, allow_disabled=allow_disabled)
    keep_active_admin(uid)
    with operations.barrier(uid):
        return await execute(core.owner_remove_data(uid))


@router.delete("/account")
async def delete_own_account(body: DeleteAccount, request: Request):
    result = await execute(core.owner_delete_self(request, request.state.user.id, body))
    response = JSONResponse(result, headers={"Clear-Site-Data": auth.CLEAR_CACHE})
    return core.owner_clear_browser(response, auth)


def _session_digest(uid: int, sid: str) -> str:
    digest = core.owner_session_digest(state.DB, uid, sid, HANDLE, clock.NOW, security_log.handle)
    if digest is None:
        raise HTTPException(404, {"code": "not_found", "message": "такой сессии нет — она уже завершена"})
    return digest


@router.get("/sessions")
async def list_sessions(request: Request):
    uid, current = request.state.user.id, request.state.digest
    return core.account_session_list(state.DB, uid, clock.NOW(), current, security_log.handle)


@router.patch("/sessions/{sid}", status_code=204)
async def rename_session(sid: str, body: SessionLabel, request: Request):
    uid = request.state.user.id
    digest = _session_digest(uid, sid)
    core.account_label(state.DB, body.label or None, digest, uid)
    return Response(status_code=204)


@router.delete("/sessions/{sid}", status_code=204)
async def end_session(sid: str, request: Request):
    if not core.owner_end_session(request, sid, _session_digest, auth, security_log):
        raise HTTPException(409, {"code": "current", "message": "эту сессию закрывает «Выйти»"})
    log.info("пользователь %d: сессия завершена", request.state.user.id)
    return Response(status_code=204)


@router.delete("/sessions")
async def end_other_sessions(request: Request):
    count = core.owner_close_others(request, auth, security_log.record)
    if count:
        log.info("пользователь %d: завершено других сессий %d", request.state.user.id, count)
    return {"ended": count}


@router.post("/emergency", status_code=204)
async def emergency(body: Emergency, request: Request):
    """Пароль — как у прочих действий из сессии (auth.confirm_password: пауза этой сессии и общий предел учётки). После проверки — без await
    до конца транзакции: завершается то, что было на момент проверки, и ничего нового не проскочит."""
    await execute(core.owner_emergency_exit(request, request.state.user.id, body.password, body.agents))
    response = Response(status_code=204, headers={"Clear-Site-Data": auth.CLEAR_CACHE})
    return core.owner_clear_browser(response, auth)


def _label(blob) -> "str | None":
    """Название чата «Агентов» у ссылки (`chat_shares.label`, шаг 53); до шага или после смены ключа — нет."""
    return core.owner_share_label(blob, security.decrypt, InvalidToken)


def _file_links(uid) -> int:
    """Действующие ссылки на файлы «Моих файлов» учётки (my_files.py: список — там же, «Мои ссылки»)."""
    return core.account_link_count(state.DB, uid, clock.NOW(), clock.NOW())


@router.get("/access")
async def access(request: Request):
    """Все выданные доступы к проектам чата и компьютеров учётки (и к исчезнувшим папкам), ссылки «Поделиться» и
    число действующих ссылок на файлы (`file_links`; сами ссылки — в «Моих файлах»)."""
    return await execute(core.owner_collect_access(request, request.state.user.id))


@router.delete("/access/members/{aid}/{pid}/{member}", status_code=204)
async def revoke_member(aid: int, pid: str, member: int, request: Request):
    """Отозвать одну выдачу без похода к мосту — и к папке, которой уже нет (`_check` проекта не нужен)."""
    import claude_code
    claude_code.check_pid(pid)
    project_access.revoke(request, aid, pid, member)
    return Response(status_code=204)


@router.delete("/access/shared/{aid}", status_code=204)
async def leave_shared(aid: int, request: Request):
    """Участник покидает совместные проекты чужого компьютера («Настройки → Агенты → Компьютеры»), без моста."""
    project_access.leave(request, aid)
    return Response(status_code=204)


@router.get("/access/shares/{share_id}/link")
async def share_link(share_id: str, request: Request):
    """«Копировать ссылку» из общего списка: адрес расшифровывается только владельцу живой ссылки; ответ — `no-store`,
    в журнал — ничего. Сменили `STUDIO_DATA_KEY` — адреса не восстановить (409 `share_key`), создать новую."""
    result = core.owner_live_share(share_id, request)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.delete("/access/shares/{share_id}", status_code=204)
async def revoke_share(share_id: str, request: Request):
    """Отключить свою ссылку «Поделиться» из общего списка: и ту, чей чат или компьютер сейчас не открыть."""
    import chat_shares
    core.owner_revoke_share(state.DB, share_id, request, (security_log.record, chat_shares._detail, auth.client_ip))
    return Response(status_code=204)


@router.delete("/access")
async def revoke_access(request: Request):
    """«Отозвать всё»: выдачи проектов чата и компьютеров, все ссылки «Поделиться» и все
    ссылки на файлы «Моих файлов» (открытый по ним файл закрывает проверка строки на каждом запросе `/f/file`)."""
    return core.owner_revoke_access(request, request.state.user.id)


@router.delete("/password-reset", status_code=204)
async def dismiss_password_reset(request: Request):
    """«Понятно» у совета после сброса пароля администратором: флаг снят, совет больше не показывается."""
    core.account_dismiss_reset(state.DB, request.state.user.id)
    return Response(status_code=204)


@router.get("/security-events")
async def security_events(request: Request, before: int | None = None):
    uid, current = request.state.user.id, security_log.handle(request.state.digest)
    return core.account_event_list(state.DB, uid, current, before, EVENTS_PAGE)
