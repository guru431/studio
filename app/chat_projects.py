"""Projects of Studio conversations. The pinned Inbox and project memory stay private."""
import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

import clock
import memory
import operations
from project_access import TERMS
import security_log
import state
from studio_native import core

router = APIRouter(prefix="/api/chat-projects")
PREVIEW_PAGE = 100


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field("", max_length=2000)
    context: str = Field("", max_length=8000)
    memory_on: bool = True


class MemberRole(BaseModel):
    role: Literal["viewer", "editor"]


class MemberIn(MemberRole):
    login: str = Field(min_length=1, max_length=254)
    term: Literal["day", "week", "month"] | None = None


class MemberPreview(MemberIn):
    offset: int = Field(default=0, ge=0, le=2**31 - 1)


class ProjectPin(BaseModel):
    pinned: bool


def inbox(uid: int) -> str:
    return f"inbox-{uid}"


def _gone():
    return HTTPException(404, {"code": "gone", "message": "проект не найден"})


def owned(uid: int, pid: str):
    return core.dialog_project_owner(state.DB, pid, uid)


def require(uid: int, pid: str):
    row = owned(uid, pid)
    if row is None:
        raise _gone()
    return row


GRANTS = (" LEFT JOIN chat_project_members g ON g.project_id = p.id AND g.user_id = :uid"
          " AND (g.expires IS NULL OR g.expires > :now)")
VISIBLE = "(p.user_id = :uid OR (p.inbox = 0 AND g.role IS NOT NULL AND u.disabled = 0))"
PROJECTS = " FROM chat_projects p JOIN users u ON u.id = p.user_id" + GRANTS


def expire(now: float) -> None:
    core.project_history_expire(state.DB, now)


def access(uid: int, pid: str, *, write: bool = False):
    return core.project_access_read(state.DB, uid, pid, clock.NOW(), (PROJECTS, VISIBLE), write, (_gone, HTTPException))


def scope(uid: int, chat_id: str) -> str | None:
    return core.dialog_project_scope(state.DB, chat_id, uid)


@router.get("")
async def list_projects(request: Request):
    return core.project_access_list(state.DB, request.state.user.id, clock.NOW(), (PROJECTS, VISIBLE), memory.enabled)


@router.put("/{pid}/pin")
async def pin_project(pid: str, body: ProjectPin, request: Request):
    return core.project_pin_save(state.DB, request.state.user.id, pid, body.pinned, (operations.check, access, _gone))


@router.post("", status_code=201)
async def create_project(body: ProjectIn, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    return core.project_save_card(state.DB, uid, uuid.uuid4().hex, body, True, clock.NOW,
                                  (memory.enabled, _gone, HTTPException))


@router.put("/{pid}")
async def save_project(pid: str, body: ProjectIn, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    return core.project_save_card(state.DB, uid, pid, body, False, clock.NOW, (memory.enabled, _gone, HTTPException))


def _memory_scope(uid: int, pid: str) -> str | None:
    return None if require(uid, pid)["inbox"] else pid


def _member_owner(request: Request, pid: str):
    core.project_members_guard(state.DB, request.state.user.id, pid, clock.NOW, _gone)


def _access_log(request: Request, kind: str) -> None:
    security_log.record(request.state.user.id, "project_member_" + kind, digest=request.state.digest)


@router.get("/{pid}/members")
async def members(pid: str, request: Request):
    _member_owner(request, pid)
    return core.dialog_project_members(state.DB, pid)


@router.post("/{pid}/members", status_code=201)
async def grant(pid: str, body: MemberIn, request: Request):
    _member_owner(request, pid)
    uid = request.state.user.id
    operations.check(uid)
    import email_accounts
    email_accounts.limit_recipients(request)
    member_id = core.project_grant_member(state.DB, uid, pid, body, TERMS, _recipient, clock.NOW)
    if member_id is None:
        raise HTTPException(409, {"code": "conflict", "message": "пользователю уже открыт доступ"})
    _access_log(request, "add")
    return {"id": member_id}


def _recipient(uid, login):
    recipient = core.dialog_project_recipient(state.DB, uid, login)
    if recipient is None:
        raise HTTPException(404, {"code": "gone", "message": "пользователь не найден"})
    return recipient


DIALOG_WRITABLE = "(c.user_id = :uid AND (p.user_id = :uid OR p.role = 'editor'))"
DIALOG_VISIBLE = "c.deleted IS NULL AND (c.user_id = :uid OR c.protected_used = 0)"


@router.post("/{pid}/members/preview")
async def member_preview(pid: str, body: MemberPreview, request: Request):
    _member_owner(request, pid)
    import email_accounts
    email_accounts.limit_recipients(request)
    member = _recipient(request.state.user.id, body.login)
    # Предпросмотр получает владелец проекта. Названия защищённых чатов участника ему недоступны.
    import chat_project_files
    return core.project_history_preview(state.DB, request.state.user.id, pid, member, body,
                                        (PREVIEW_PAGE, DIALOG_WRITABLE), chat_project_files.member_preview)


def revoke_all(uid):
    return core.project_history_revoke(state.DB, uid)


@router.patch("/{pid}/members/{member_id}", status_code=204)
async def change_role(pid: str, member_id: int, body: MemberRole, request: Request):
    _member_owner(request, pid)
    operations.check(request.state.user.id)
    if not core.dialog_project_role(state.DB, body.role, pid, member_id):
        raise _gone()
    _access_log(request, "change")


@router.delete("/{pid}/members/{member_id}", status_code=204)
async def revoke(pid: str, member_id: int, request: Request):
    _member_owner(request, pid)
    operations.check(request.state.user.id)
    if core.dialog_project_revoke(state.DB, pid, member_id):
        _access_log(request, "remove")


@router.delete("/{pid}/membership", status_code=204)
async def leave(pid: str, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    if access(uid, pid)["role"] is None:
        raise _gone()
    core.dialog_project_revoke(state.DB, pid, uid)
    security_log.record(uid, "project_leave", digest=request.state.digest, detail="chat")


@router.get("/{pid}/chats/{chat_id}")
async def read_dialog(pid: str, chat_id: str, request: Request):
    access(request.state.user.id, pid)
    result = core.project_history_read(state.DB, request.state.user.id, pid, chat_id)
    if result is None:
        raise HTTPException(404, {"code": "gone", "message": "такого диалога нет"})
    return result


@router.get("/{pid}/memory")
async def list_memory(pid: str, request: Request):
    uid = request.state.user.id
    return {"items": memory.list_for(uid, _memory_scope(uid, pid))}


@router.post("/{pid}/memory", status_code=201)
async def add_memory(pid: str, body: memory.MemoryIn, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    return {"id": memory.save(uid, body.text, _memory_scope(uid, pid))}


@router.delete("/{pid}/memory/{item_id}", status_code=204)
async def delete_memory(pid: str, item_id: str, request: Request):
    uid = request.state.user.id
    if not memory.forget(uid, item_id, _memory_scope(uid, pid)):
        raise HTTPException(404, {"code": "gone", "message": "запись памяти не найдена"})
