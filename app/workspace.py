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
import json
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
    place = state.DB.execute("SELECT panel_id, agent_id, project, view, pinned_projects FROM code_place WHERE user_id = ?",
                             (user_id,)).fetchone()
    rows = state.DB.execute("SELECT agent_id, project, tabs, active, touched, rowid AS position FROM code_tabs WHERE user_id = ?"
                            " UNION ALL SELECT agent_id, project, tabs, active, touched, rowid FROM code_member_tabs"
                            " WHERE user_id = ? ORDER BY touched DESC, position DESC", (user_id, user_id))
    def allowed(aid, pid=None):
        if aid is None:
            return False
        try:
            project_access.agent(user_id, aid, pid, shared=True)
            return True
        except HTTPException:
            return False
    return core.workspace_doc(place, rows, allowed)


def _table(uid: int, aid: int) -> str:
    owner = state.DB.execute("SELECT user_id FROM agents WHERE id = ?", (aid,)).fetchone()
    return "code_tabs" if owner and owner[0] == uid else "code_member_tabs"


def _tabs(uid: int, aid: int, pid: str) -> "tuple[list[str], str | None] | None":
    row = state.DB.execute(f"SELECT tabs, active FROM {_table(uid, aid)} WHERE user_id = ? AND agent_id = ? AND project = ?",
                           (uid, aid, pid)).fetchone()
    return None if row is None else (json.loads(row["tabs"]), row["active"])


def _open(uid: int, aid: int, pid: str, chat: str) -> None:
    """Вкладка — в конец ряда, если её нет, и активна; проект — открытый (вид «Чат»)."""
    table = _table(uid, aid)
    tabs, _ = _tabs(uid, aid, pid) or ([], None)
    core.tab_open(tabs, chat, TABS_MAX)
    state.DB.execute(f"INSERT INTO {table}(user_id, agent_id, project, tabs, active, touched) VALUES (?, ?, ?, ?, ?, ?)"
                     " ON CONFLICT DO UPDATE SET tabs = excluded.tabs, active = excluded.active,"
                     " touched = excluded.touched", (uid, aid, pid, core.json_encode(tabs), chat, clock.NOW()))
    extra = state.DB.execute(
        "SELECT 0 AS member, rowid AS pos, touched FROM code_tabs WHERE user_id = ?"
        " UNION ALL SELECT 1, rowid, touched FROM code_member_tabs WHERE user_id = ?"
        " ORDER BY touched DESC, pos DESC LIMIT -1 OFFSET ?", (uid, uid, PROJECTS_MAX)).fetchall()
    for member, pos, _ in extra:
        stale = "code_member_tabs" if member else "code_tabs"
        state.DB.execute(f"DELETE FROM {stale} WHERE user_id = ? AND rowid = ?", (uid, pos))
    _place(uid, aid, pid, "chat")


def _close(uid: int, aid: int, pid: str, chat: str) -> None:
    """Вкладка уходит; активная — соседняя справа, иначе слева; последняя — проект без вкладок. Чужая — ничего."""
    table = _table(uid, aid)
    tabs, active = _tabs(uid, aid, pid) or ([], None)
    changed, active = core.tab_close(tabs, chat, active)
    if not changed:
        return
    if not tabs:
        state.DB.execute(f"DELETE FROM {table} WHERE user_id = ? AND agent_id = ? AND project = ?", (uid, aid, pid))
        return
    state.DB.execute(f"UPDATE {table} SET tabs = ?, active = ? WHERE user_id = ? AND agent_id = ? AND project = ?",
                     (core.json_encode(tabs), active, uid, aid, pid))


def drop_chat(aid: int, pid: str, chat: str) -> None:
    """Удалённая сессия уходит из вкладок владельца и участников проекта (`_close` каждому)."""
    for table in ("code_tabs", "code_member_tabs"):
        for row in state.DB.execute(f"SELECT user_id FROM {table} WHERE agent_id = ? AND project = ?",
                                    (aid, pid)).fetchall():
            _close(row["user_id"], aid, pid, chat)


def _move(uid: int, aid: int, pid: str, chat: str, index: int) -> None:
    """Вкладка — на место index (дальше конца — в конец); активная и `touched` прежние. Чужая — ничего."""
    tabs, _ = _tabs(uid, aid, pid) or ([], None)
    if not core.tab_move(tabs, chat, index):
        return
    state.DB.execute(f"UPDATE {_table(uid, aid)} SET tabs = ? WHERE user_id = ? AND agent_id = ? AND project = ?",
                     (core.json_encode(tabs), uid, aid, pid))


def _place(uid: int, aid: int, pid: str, view: str) -> None:
    state.DB.execute("INSERT INTO code_place(user_id, agent_id, project, view) VALUES (?, ?, ?, ?)"
                     " ON CONFLICT(user_id) DO UPDATE SET agent_id = excluded.agent_id, project = excluded.project,"
                     " view = excluded.view", (uid, aid, pid, view))
    state.DB.execute(f"UPDATE {_table(uid, aid)} SET touched = ? WHERE user_id = ? AND agent_id = ? AND project = ?",
                     (clock.NOW(), uid, aid, pid))


def _panel(uid: int, aid: int) -> None:
    state.DB.execute("INSERT INTO code_place(user_id, panel_id) VALUES (?, ?)"
                     " ON CONFLICT(user_id) DO UPDATE SET panel_id = excluded.panel_id", (uid, aid))


def _pin(uid: int, aid: int, pid: str, pinned: bool) -> None:
    """Закрепление проекта независимо от открытых вкладок этого проекта."""
    row = state.DB.execute("SELECT pinned_projects FROM code_place WHERE user_id = ?", (uid,)).fetchone()
    pins = core.workspace_pins(json.loads(row[0]) if row else [], aid, pid, pinned, PROJECTS_MAX)
    state.DB.execute("INSERT INTO code_place(user_id, pinned_projects) VALUES (?, ?)"
                     " ON CONFLICT(user_id) DO UPDATE SET pinned_projects = excluded.pinned_projects",
                     (uid, core.json_encode(pins)))


@router.get("/workspace")
async def get_workspace(request: Request):
    return doc(request.state.user.id)


@router.patch("/workspace")
async def patch_workspace(body: Action, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    claude_code.own_agent(request, body.aid, shared=body.op == "panel", pid=body.pid)
    if body.pid is not None:
        claude_code.check_pid(body.pid)
    if body.chat is not None:
        claude_code.check_chat(body.chat)
    state.DB.execute("BEGIN IMMEDIATE")
    try:
        if body.op == "open":
            _open(uid, body.aid, body.pid, body.chat)
        elif body.op == "close":
            _close(uid, body.aid, body.pid, body.chat)
        elif body.op == "place":
            _place(uid, body.aid, body.pid, body.view)
        elif body.op == "move":
            _move(uid, body.aid, body.pid, body.chat, body.index)
        elif body.op == "pin":
            _pin(uid, body.aid, body.pid, body.pinned)
        else:
            _panel(uid, body.aid)
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    return doc(uid)
