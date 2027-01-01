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
from studio_native import core, execute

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


#: Истёкшие выдачи — прочь, как отзыв (`drop`, `wake`): при первом обращении к выдачам после срока. Внутри
#: чужой транзакции не снимает — фильтр `LIVE` всё равно их не пропустит.
expire = core.project_expire_members
projects = core.project_memberships

#: Роль действующей выдачи участника (`editor`, `viewer`); владелец компьютера и чужой — None.
role = core.project_current_role

#: Изменяющее действие (ход, ответ на карточку, правка, новый чат, отметка чата) наблюдателю — 403 до моста.
editable = core.project_editable
agent = core.project_accessible
owner = core.project_owner


class Member(BaseModel):
    login: str = Field(min_length=1, max_length=254)
    role: Literal["editor", "viewer"] = "editor"
    term: Literal["day", "week", "month"] | None = None


class Role(BaseModel):
    role: Literal["editor", "viewer"]


async def _check(request: Request, aid: int, pid: str):
    await execute(core.workspace_verify_project(request, aid, pid))


@router.get("")
async def members(aid: int, pid: str, request: Request):
    return await execute(core.project_member_request(request, aid, pid, None))


#: Выдача и отзыв — в журнал безопасности владельца и в историю подключений компьютера: украденная сессия не
#: выдаст доступ молча. Только виды и id — ни логинов, ни проектов.
_journal = core.project_member_event

#: В транзакции зовущего: выдачи `(agent_id, project, user_id)` — прочь вместе с личными вкладками и местом
#: участника и его ссылками «Поделиться» на этот проект (их создавал прежний код). После COMMIT — `wake(grants)`.
drop = core.project_remove_grants

#: После отзыва: память службы участника о проекте — прочь, потоки компьютера — разбудить.
wake = core.project_wake_revoked

#: Все выдачи на компьютерах учётки, и к проектам, которых уже нет (выдача привязана к имени папки).
granted = core.project_granted

#: Отозвать одну выдачу компьютера владельца без похода к мосту: папку могли удалить или переименовать.
revoke = core.project_revoke
notify_revoked = core.project_notify_members

#: Участник сам покидает совместные проекты чужого компьютера: снимаются его выдачи (и к исчезнувшим папкам).
#: След — в журнале безопасности участника и в истории подключений владельца (`claude_code.MEMBER`, без id и
#: адреса участника, как новый чат участника). Свой компьютер так не «покинуть» — 404.
leave = core.project_leave


@router.post("", status_code=201)
async def add_member(aid: int, pid: str, body: Member, request: Request):
    return await execute(core.project_member_request(request, aid, pid, body))


@router.patch("/{uid}")
async def set_role(aid: int, pid: str, uid: int, body: Role, request: Request):
    """Сменить роль участника без пересоздания выдачи (срок, вкладки и место сохраняются). Понижение — без моста,
    как отзыв: папку могли переименовать. Повышение до соавтора даёт ход и правку файлов — требует того же, что
    выдача (`_check`: проект есть, компьютер открыт этой сессией, PIN). Журнал — как выдача (`project_member_add`,
    `member_add`): права участника изменились."""
    return await execute(core.workspace_change_member(request, aid, pid, uid, body.role))


@router.delete("/{uid}", status_code=204)
async def remove_member(aid: int, pid: str, uid: int, request: Request):
    core.project_remove_member(request, aid, pid, uid)
