"""Ветки, рабочие деревья и сравнения Git на компьютере проекта."""
from pydantic import BaseModel
import bridge
import code_transport
import project_access
from code_files import BAD_PATH, PathBody, _strings, check_path
from code_transport import ODD, _refuse, _relay, check_pid, own_agent, require_capability
from fastapi import APIRouter, Request
from pydantic import Field

router = APIRouter()


class WorktreeName(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,30}$")


@router.get("/agents/{aid}/projects/{pid}/worktrees")
async def worktree_list(aid: int, pid: str, request: Request):
    project_access.owner(request, aid)
    check_pid(pid)
    require_capability(aid, "worktrees")
    return _relay(await code_transport.ask(request, aid, "worktrees", project=pid))


@router.post("/agents/{aid}/projects/{pid}/worktrees")
async def worktree_create(aid: int, pid: str, body: WorktreeName, request: Request):
    project_access.owner(request, aid)
    check_pid(pid)
    require_capability(aid, "worktrees")
    return _relay(await code_transport.ask(request, aid, "worktree_create", project=pid, query=body.name))


@router.get("/agents/{aid}/projects/{pid}/git")
async def git(aid: int, pid: str, request: Request):
    agent = own_agent(request, aid)
    check_pid(pid)
    data = await code_transport.ask(request, aid, "git", project=pid)
    link = bridge.LINKS.get(aid)
    if agent["user_id"] == request.state.user.id and link is not None and link.hello.get("git_compare") is True:
        data = {**data, "compare": True}
    return _relay(data)


@router.post("/agents/{aid}/projects/{pid}/git/compare")
async def git_compare(aid: int, pid: str, body: PathBody, request: Request):
    """Один путь в теле запроса. Версию из HEAD видит владелец компьютера."""
    agent = own_agent(request, aid)
    if agent["user_id"] != request.state.user.id:
        raise _refuse(404, "not_found", "нет такого компьютера", computer=True)
    check_pid(pid)
    path = check_path(body.path)
    if not path:
        raise _refuse(422, "path", BAD_PATH)
    require_capability(aid, "git_compare")
    result = await code_transport.ask(request, aid, "git_compare", project=pid, path=path)
    texts = _strings(result, "before", "after")
    if type(result.get("exists")) is not bool or any(len(value.encode("utf-8", "surrogatepass")) > 2 * 1024 * 1024 for value in texts.values()):
        raise _refuse(502, "bridge", ODD)
    return _relay({**texts, "exists": result["exists"]})
