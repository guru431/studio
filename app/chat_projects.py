"""Projects of Studio conversations. The pinned Inbox and project memory stay private."""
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


inbox = core.chat_project_inbox
_gone = core.chat_project_missing
owned = core.chat_project_owned
require = core.chat_project_require


GRANTS, VISIBLE, PROJECTS, DIALOG_WRITABLE, DIALOG_VISIBLE = core.chat_project_filters()


expire = core.chat_project_expire
access = core.chat_project_access
scope = core.chat_project_scope


@router.get("")
async def list_projects(request: Request):
    return core.chat_project_catalog(request)


@router.put("/{pid}/pin")
async def pin_project(pid: str, body: ProjectPin, request: Request):
    return core.chat_project_set_pin(request, pid, body.pinned)


@router.post("", status_code=201)
async def create_project(body: ProjectIn, request: Request):
    return core.chat_project_save(request, None, body)


@router.put("/{pid}")
async def save_project(pid: str, body: ProjectIn, request: Request):
    return core.chat_project_save(request, pid, body)


_memory_scope = core.chat_project_memory_scope
_member_owner = core.chat_project_guard
_access_log = core.chat_project_log


@router.get("/{pid}/members")
async def members(pid: str, request: Request):
    return core.chat_project_members(request, pid)


@router.post("/{pid}/members", status_code=201)
async def grant(pid: str, body: MemberIn, request: Request):
    return core.chat_project_invite(request, pid, body, False)


def _recipient(uid, login):
    return core.chat_project_recipient(uid, login)


@router.post("/{pid}/members/preview")
async def member_preview(pid: str, body: MemberPreview, request: Request):
    return core.chat_project_invite(request, pid, body, True)


revoke_all = core.chat_project_revoke_all


@router.patch("/{pid}/members/{member_id}", status_code=204)
async def change_role(pid: str, member_id: int, body: MemberRole, request: Request):
    core.chat_project_member(request, pid, member_id, body.role)


@router.delete("/{pid}/members/{member_id}", status_code=204)
async def revoke(pid: str, member_id: int, request: Request):
    core.chat_project_member(request, pid, member_id, None)


@router.delete("/{pid}/membership", status_code=204)
async def leave(pid: str, request: Request):
    core.chat_project_leave(request, pid)


@router.get("/{pid}/chats/{chat_id}")
async def read_dialog(pid: str, chat_id: str, request: Request):
    return core.chat_project_dialog(request, pid, chat_id)


@router.get("/{pid}/memory")
async def list_memory(pid: str, request: Request):
    return core.chat_project_memory(request, pid, None, None)


@router.post("/{pid}/memory", status_code=201)
async def add_memory(pid: str, body: memory.MemoryIn, request: Request):
    return core.chat_project_memory(request, pid, body.text, None)


@router.delete("/{pid}/memory/{item_id}", status_code=204)
async def delete_memory(pid: str, item_id: str, request: Request):
    core.chat_project_memory(request, pid, None, item_id)
