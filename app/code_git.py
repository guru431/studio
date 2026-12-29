"""Ветки, рабочие деревья и сравнения Git на компьютере проекта."""
from pydantic import BaseModel
import bridge
import code_transport
from code_files import BAD_PATH, PathBody, check_path
from code_transport import REMOTE, _relay, check_pid, own_agent, require_capability
from fastapi import APIRouter, Request
from pydantic import Field

router = APIRouter()


class WorktreeName(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,30}$")


@router.get("/agents/{aid}/projects/{pid}/worktrees")
async def worktree_list(aid: int, pid: str, request: Request):
    code_transport.project_request(request, aid, pid, owner=True, capability="worktrees")
    return _relay(await code_transport.ask(request, aid, "worktrees", project=pid))


@router.post("/agents/{aid}/projects/{pid}/worktrees")
async def worktree_create(aid: int, pid: str, body: WorktreeName, request: Request):
    code_transport.project_request(request, aid, pid, owner=True, capability="worktrees")
    return _relay(await code_transport.ask(request, aid, "worktree_create", project=pid, query=body.name))


@router.get("/agents/{aid}/projects/{pid}/git")
async def git(aid: int, pid: str, request: Request):
    agent = code_transport.project_request(request, aid, pid)
    data = await code_transport.ask(request, aid, "git", project=pid)
    return _relay(REMOTE.git_view(data, agent["user_id"], request.state.user.id, bridge.LINKS.get(aid)))


@router.post("/agents/{aid}/projects/{pid}/git/compare")
async def git_compare(aid: int, pid: str, body: PathBody, request: Request):
    """Один путь в теле запроса. Версию из HEAD видит владелец компьютера."""
    agent = own_agent(request, aid)
    path = REMOTE.git_path(request, agent, (aid, pid, body.path), (check_pid, check_path, require_capability), BAD_PATH)
    result = await code_transport.ask(request, aid, "git_compare", project=pid, path=path)
    return REMOTE.git_result(result, _relay)
