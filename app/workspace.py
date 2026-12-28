"""Рабочее место раздела «Claude Code» (спека 2026-10-29-studio-code-workspace-design, 6.8): компьютер панели,
открытый проект и вид, вкладки каждого проекта — в учётке, все устройства видят одно.

- Только id: компьютер, `pid` (16 hex), UUID сессий, вид `chat|files|git`. Ни имён, ни названий, ни путей; журнала нет.
- Запись — действиями, не документом: каждое применяется одной транзакцией к тому, что лежит в базе, и меняет только
  своё. Телефон со вчерашним документом не сотрёт вкладки, открытые сегодня на компьютере, и после «Удалить всю
  историю» не вернёт стёртые номера.
- К мосту не ходит: проверяет только, что компьютер свой (`claude_code.own_agent`), и вид полей.
- Пределы: вкладок в проекте — `TABS_MAX` (лишняя — самая левая неактивная), проектов с вкладками — `PROJECTS_MAX`
  (лишний — открытый раньше всех).
- `move` — перестановка вкладки (перетаскивание, Shift+стрелки): место `index` в ряду, дальше конца — в конец;
  активная, вид и порядок проектов не меняются; вкладки нет — ничего.
"""
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, StrictInt, model_validator

import claude_code
import clock
import operations
import project_access
import state
from studio_native import core

router = APIRouter(prefix="/api/code")

TABS_MAX = 20
PROJECTS_MAX = 100
#: действие → поля, без которых его нет
NEEDS = {"open": ("pid", "chat"), "close": ("pid", "chat"), "place": ("pid", "view"), "panel": (),
         "move": ("pid", "chat", "index"), "pin": ("pid", "pinned")}


class Action(BaseModel):
    op: Literal["open", "close", "place", "panel", "move", "pin"]
    aid: StrictInt
    pid: str | None = None
    chat: str | None = None
    view: Literal["chat", "files", "git"] | None = None
    index: StrictInt | None = Field(default=None, ge=0, lt=TABS_MAX)
    pinned: bool | None = Field(default=None, strict=True)

    @model_validator(mode="after")
    def _needs(self):
        if any(getattr(self, name) is None for name in NEEDS[self.op]):
            raise ValueError("fields")
        return self


def doc(user_id: int) -> dict:
    """Документ рабочего места: `panel`, `place` (компьютер отозван — `null`), проекты по убыванию `touched`."""
    def allowed(aid, pid=None):
        if aid is None:
            return False
        try:
            project_access.agent(user_id, aid, pid, shared=True)
            return True
        except HTTPException:
            return False
    return core.workspace_load(state.DB, user_id, allowed)


def drop_chat(aid: int, pid: str, chat: str) -> None:
    """Закрыть удалённую сессию во вкладках владельца и участников проекта."""
    core.workspace_forget_chat(state.DB, aid, pid, chat)


@router.get("/workspace")
async def get_workspace(request: Request):
    return doc(request.state.user.id)


@router.patch("/workspace")
async def patch_workspace(body: Action, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    agent = claude_code.own_agent(request, body.aid, shared=body.op == "panel", pid=body.pid)
    member = agent["user_id"] != uid
    if body.pid is not None:
        claude_code.check_pid(body.pid)
    if body.chat is not None:
        claude_code.check_chat(body.chat)
    with state.transaction(immediate=True, nested=False):
        core.workspace_change(state.DB, uid, body, member, clock.NOW(), TABS_MAX, PROJECTS_MAX)
    return doc(uid)
