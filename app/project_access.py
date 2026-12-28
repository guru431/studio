"""Участники проектов: явное разрешение владельца, только id в базе и журнале.

Выдача привязана к pid, а pid — к имени папки: удаление или переименование папки выдачу не снимает, новая папка
с тем же именем открывается прежнему участнику. Поэтому отзыв (`revoke`) моста не спрашивает, а все выдачи
владельца, и к исчезнувшим папкам, видны и отзываются в «Настройки → Защита» (account.py `/api/me/access`).
Аварийный выход снимает их всегда (`granted`, `drop`, `wake`).

Роль выдачи (шаг 76): соавтор (`editor`) или наблюдатель (`viewer`) — ему сервер пропускает только читающие
просьбы `READ_OPS`, изменяющие маршруты — 403 `readonly` (`editable`). Срок (`expires`, `TERMS`): истёкшая выдача
не действует и снимается при первом обращении (`expire`)."""
import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

import auth
import bridge
import clock
import security_log
import state
from studio_native import core

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/code/agents/{aid}/projects/{pid}/members")

#: сроки выдачи «на день / неделю / месяц», секунды; без срока — бессрочно
TERMS = {"day": 86400, "week": 7 * 86400, "month": 30 * 86400}
#: просьбы мосту, которые наблюдатель может слать: чтение проекта, чатов, файлов и git — без хода, ответа на
#: карточки, правки файлов и новых чатов. `state` читает настройки и контекст (мост ничего не пишет)
READ_OPS = frozenset({"projects", "activity", "project_summary", "chats", "history", "history_image", "state", "watch",
                      "files", "file_stats", "file_suggestions", "file_search", "chat_search", "subagents", "subagent_history", "unsent_ack",
                      "read", "read_part", "raw", "visualization", "git", "skills", "skill"})
READONLY = "у наблюдателя проекта — только просмотр"
#: действует ли выдача сейчас (`?` — clock.NOW())
LIVE = "(m.expires IS NULL OR m.expires > ?)"


def expire() -> None:
    """Истёкшие выдачи — прочь, как отзыв (`drop`, `wake`): при первом обращении к выдачам после срока. Внутри
    чужой транзакции не снимает — фильтр `LIVE` всё равно их не пропустит."""
    if state.DB.in_transaction or state.DB.execute(
            "SELECT 1 FROM project_members WHERE expires <= ? LIMIT 1", (clock.NOW(),)).fetchone() is None:
        return
    with state.transaction(immediate=True, nested=False):
        grants = core.project_expire_grants(state.DB, clock.NOW())
    wake(grants)
    log.info("истекли выдачи доступа к проектам — %d", len(grants))


def projects(uid: int, aid: int) -> list[str]:
    expire()
    return core.member_projects(state.DB, uid, aid, LIVE, clock.NOW())


def role(uid: int, aid: int, pid: str | None) -> str | None:
    """Роль действующей выдачи участника (`editor`, `viewer`); владелец компьютера и чужой — None."""
    return core.member_project_role(state.DB, uid, aid, pid, LIVE, clock.NOW)


def editable(request: Request, aid: int, pid: str | None) -> None:
    """Изменяющее действие (ход, ответ на карточку, правка, новый чат, отметка чата) наблюдателю — 403 до моста."""
    if role(request.state.user.id, aid, pid) == "viewer":
        raise HTTPException(403, {"code": "readonly", "message": READONLY})


def agent(uid: int, aid: int, pid: str | None = None, *, shared: bool = False):
    row = core.member_agent(state.DB, uid, aid, pid, shared, projects)
    if row is not None:
        return row
    raise HTTPException(404, {"code": "not_found", "message": "нет такого компьютера", "computer": True})


def owner(request: Request, aid: int):
    return agent(request.state.user.id, aid)


class Member(BaseModel):
    login: str = Field(min_length=1, max_length=254)
    role: Literal["editor", "viewer"] = "editor"
    term: Literal["day", "week", "month"] | None = None


class Role(BaseModel):
    role: Literal["editor", "viewer"]


async def _check(request: Request, aid: int, pid: str):
    import claude_code
    if owner(request, aid)["platform"] == "android":
        raise HTTPException(409, {"code": "unsupported", "message": "Телефон доступен только владельцу"})
    claude_code.check_pid(pid)
    # Подтверждает существование проекта и PIN владельца; названия не сохраняются.
    found = await claude_code.ask(request, aid, "projects")
    owner(request, aid)
    if not core.project_present(found, pid):
        raise HTTPException(404, {"code": "not_found", "message": "нет такого проекта"})


@router.get("")
async def members(aid: int, pid: str, request: Request):
    await _check(request, aid, pid)
    expire()
    return core.member_listing(state.DB, aid, pid, LIVE, clock.NOW())


def _journal(request: Request, row, kind: str) -> None:
    """Выдача и отзыв — в журнал безопасности владельца и в историю подключений компьютера: украденная сессия не
    выдаст доступ молча. Только виды и id — ни логинов, ни проектов."""
    ip = auth.client_ip(request)
    security_log.record(request.state.user.id, "project_member_" + kind, digest=request.state.digest, ip=ip)
    bridge.record(request.state.user.id, row["id"], row["name"], "member_" + kind, device=bridge.device(request), ip=ip)


def drop(grants) -> None:
    """В транзакции зовущего: выдачи `(agent_id, project, user_id)` — прочь вместе с личными вкладками и местом
    участника и его ссылками «Поделиться» на этот проект (их создавал прежний код). После COMMIT — `wake(grants)`."""
    core.project_drop_grants(state.DB, grants)


def wake(grants) -> None:
    """После отзыва: память службы участника о проекте — прочь, потоки компьютера — разбудить."""
    import claude_code
    # Генератор SSE проверяет разрешение до выдачи каждого события. Будим и тихие потоки.
    core.member_notify_revoked(grants, claude_code.PDFS, claude_code.code_visualizations.VIEWS, bridge.WATCHERS)


def granted(owner_id: int) -> list[tuple[int, str, int]]:
    """Все выдачи на компьютерах учётки, и к проектам, которых уже нет (выдача привязана к имени папки)."""
    expire()
    return core.owner_grants(state.DB, owner_id)


def revoke(request: Request, aid: int, pid: str, uid: int) -> bool:
    """Отозвать одну выдачу компьютера владельца без похода к мосту: папку могли удалить или переименовать."""
    row = owner(request, aid)
    with state.transaction(immediate=True, nested=False):
        found = core.project_revoke_grant(state.DB, aid, pid, uid)
    wake([(aid, pid, uid)])
    if found:
        _journal(request, row, "remove")
        log.info("пользователь %d: отозван доступ участника %d к проекту компьютера %d", request.state.user.id, uid, aid)
    return found


def notify_revoked(request: Request, grants) -> None:
    wake(grants)
    for row in core.project_revoked_agents(state.DB, request.state.user.id, grants):
        _journal(request, row, "remove")
    if grants:
        log.info("пользователь %d: отозваны все доступы к проектам компьютеров — %d", request.state.user.id, len(grants))


def leave(request: Request, aid: int) -> int:
    """Участник сам покидает совместные проекты чужого компьютера: снимаются его выдачи (и к исчезнувшим папкам).
    След — в журнале безопасности участника и в истории подключений владельца (`claude_code.MEMBER`, без id и
    адреса участника, как новый чат участника). Свой компьютер так не «покинуть» — 404."""
    import claude_code
    uid = request.state.user.id
    with state.transaction(immediate=True, nested=False):
        row, grants = core.project_leave_grants(state.DB, aid, uid)
    if not grants:
        raise HTTPException(404, {"code": "not_found", "message": "нет такого компьютера", "computer": True})
    wake(grants)
    security_log.record(uid, "project_leave", digest=request.state.digest, ip=auth.client_ip(request))
    bridge.record(row["user_id"], aid, row["name"], "member_remove", device=claude_code.MEMBER)
    log.info("пользователь %d: покинул совместные проекты компьютера %d — %d", uid, aid, len(grants))
    return len(grants)


@router.post("", status_code=201)
async def add_member(aid: int, pid: str, body: Member, request: Request):
    await _check(request, aid, pid)
    link = bridge.LINKS.get(aid)
    if link is None or not link.hello.get("project_sharing"):
        raise HTTPException(409, {"code": "unsupported", "message": "обновите мост на компьютере до 0.19.0 для совместной работы"})
    import email_accounts
    email_accounts.limit_recipients(request)
    result = core.member_assign(state.DB, request.state.user.id, aid, pid, body, TERMS, (clock.NOW, expire))
    if result is None:
        raise HTTPException(422, {"code": "member", "message": "укажите логин или email другого активного пользователя Студии"})
    member, created = result
    if created:
        _journal(request, owner(request, aid), "add")
        log.info("пользователь %d: выдан доступ участнику %d к проекту компьютера %d",
                 request.state.user.id, member, aid)
    return {"id": member}


@router.patch("/{uid}")
async def set_role(aid: int, pid: str, uid: int, body: Role, request: Request):
    """Сменить роль участника без пересоздания выдачи (срок, вкладки и место сохраняются). Понижение — без моста,
    как отзыв: папку могли переименовать. Повышение до соавтора даёт ход и правку файлов — требует того же, что
    выдача (`_check`: проект есть, компьютер открыт этой сессией, PIN). Журнал — как выдача (`project_member_add`,
    `member_add`): права участника изменились."""
    import claude_code
    row = owner(request, aid)
    claude_code.check_pid(pid)
    expire()
    current = core.member_role_change(state.DB, aid, pid, uid, body.role)
    if current is None:
        raise HTTPException(404, {"code": "not_found", "message": "нет такого участника"})
    confirm, update = current
    if confirm:
        await _check(request, aid, pid)
        expire()
    if not state.DB.execute(*update).rowcount:
        raise HTTPException(404, {"code": "not_found", "message": "нет такого участника"})
    _journal(request, row, "add")
    log.info("пользователь %d: роль участника %d проекта компьютера %d изменена", request.state.user.id, uid, aid)
    return {"role": body.role}


@router.delete("/{uid}", status_code=204)
async def remove_member(aid: int, pid: str, uid: int, request: Request):
    import claude_code
    owner(request, aid)
    claude_code.check_pid(pid)
    revoke(request, aid, pid, uid)
