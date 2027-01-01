"""Ветки, рабочие деревья и сравнения Git на компьютере проекта."""
from pydantic import BaseModel
import bridge
from code_files import BAD_PATH, PathBody, check_path
from code_transport import REMOTE, _relay, check_pid, own_agent, require_capability
from fastapi import APIRouter, Request
from pydantic import Field
from studio_native import core, execute

router = APIRouter()


class WorktreeName(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,30}$")


@router.get("/agents/{aid}/projects/{pid}/worktrees")
async def worktree_list(aid: int, pid: str, request: Request):
    return await execute(core.workspace_git_request(request, aid, pid, "worktrees", None))


@router.post("/agents/{aid}/projects/{pid}/worktrees")
async def worktree_create(aid: int, pid: str, body: WorktreeName, request: Request):
    return await execute(core.workspace_git_request(request, aid, pid, "worktree_create", body))


@router.get("/agents/{aid}/projects/{pid}/git")
async def git(aid: int, pid: str, request: Request):
    return await execute(core.workspace_git_request(request, aid, pid, "git", None))


@router.post("/agents/{aid}/projects/{pid}/git/compare")
async def git_compare(aid: int, pid: str, body: PathBody, request: Request):
    """Один путь в теле запроса. Версию из HEAD видит владелец компьютера."""
    return await execute(core.workspace_git_request(request, aid, pid, "git_compare", body))
