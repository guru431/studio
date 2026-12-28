"""Группы доступа к общим API моделей, MCP и отдельным инструментам MCP (шаг схемы 56) и к Studio CLI.

- Правило — на общее подключение (`kind = 'connection'`) или сервер MCP (`kind = 'mcp'`, `tool = ''`), либо на
  инструмент MCP (`tool` — имя). Нет правила — «все пользователи»; правило с группами — их участникам; правило без
  групп (и правило, все группы которого удалены) — только администраторам.
- Инструмент: доступ к серверу И (нет правила инструмента ИЛИ участник одной из его групп).
- Администратор (`users.is_admin`) видит всё общее; `uid None` — управление общим из панели, без правил.
- Правила бывают только у общих строк (`set_rule` отказывает личным), а id подключений и серверов не повторяются:
  фильтр (`shared_filter`) проверяет только id и личных строк не касается.
- Состояние — только в базе, без кэша: правка администратора действует со следующего запроса.
- Журнал — только id и числа: имена групп и инструментов туда не пишутся.
"""
import hashlib
import hmac
import logging

from fastapi import HTTPException

import clock
import security
import state
from studio_native import core

KINDS = {"connection": "connections", "mcp": "mcp_servers"}

#: Перед откатом на код схемы 55 (правил он не читает — закрытое стало бы общим для всех), служба остановлена:
#: общее подключение с правилом теряет ключ (прежний код отвечает «токен не расшифрован» и в фоновых путях, где
#: подключение взято из строки истории), общий MCP с правилом сервера или инструмента выключается. Прежние значения —
#: в `access_rollback`; повторный запуск их не затирает.
ROLLBACK_56 = """BEGIN;
INSERT OR IGNORE INTO access_rollback(kind, item_id, token_enc)
  SELECT 'connection', id, token_enc FROM connections WHERE user_id IS NULL
     AND EXISTS (SELECT 1 FROM access_rules r WHERE r.kind = 'connection' AND r.item_id = connections.id);
UPDATE connections SET token_enc = X'00'
 WHERE id IN (SELECT item_id FROM access_rollback WHERE kind = 'connection');
INSERT OR IGNORE INTO access_rollback(kind, item_id, enabled)
  SELECT 'mcp', id, enabled FROM mcp_servers WHERE user_id IS NULL
     AND EXISTS (SELECT 1 FROM access_rules r WHERE r.kind = 'mcp' AND r.item_id = mcp_servers.id);
UPDATE mcp_servers SET enabled = 0 WHERE id IN (SELECT item_id FROM access_rollback WHERE kind = 'mcp');
COMMIT;
"""

#: После возврата вперёд (выполняет `forward` при старте службы): ключи и включённость из `access_rollback`. Ключ,
#: введённый заново, и сервер, включённый прежним кодом, не трогаются.
FORWARD_56 = """BEGIN;
UPDATE connections SET token_enc = (SELECT b.token_enc FROM access_rollback b
       WHERE b.kind = 'connection' AND b.item_id = connections.id)
 WHERE token_enc = X'00' AND id IN (SELECT item_id FROM access_rollback WHERE kind = 'connection');
UPDATE mcp_servers SET enabled = (SELECT b.enabled FROM access_rollback b
       WHERE b.kind = 'mcp' AND b.item_id = mcp_servers.id)
 WHERE enabled = 0 AND id IN (SELECT item_id FROM access_rollback WHERE kind = 'mcp');
DELETE FROM access_rollback;
COMMIT;
"""

log = logging.getLogger("studio")


def forward() -> None:
    """При старте службы: работает новый код — значит, мы снова впереди отката; `FORWARD_56`, если есть что вернуть."""
    count = state.DB.execute("SELECT count(*) FROM access_rollback").fetchone()[0]
    if count:
        state.DB.executescript(FORWARD_56)
        log.info("доступ: после отката возвращено строк %d", count)


def _bad(code: str, message: str, status: int = 422) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def is_admin(uid: int) -> bool:
    row = state.DB.execute("SELECT is_admin FROM users WHERE id = ?", (uid,)).fetchone()
    return row is not None and bool(row["is_admin"])


#: правило строки открыто учётке: нет правила или учётка — участник одной из его групп
def _open(uid: int, kind: str, item_id: int, tool: str | None = None) -> bool:
    return bool(state.DB.execute(*core.access_query(uid, kind, item_id, tool)).fetchone()[0])


def allowed(uid: int | None, kind: str, item_id: int) -> bool:
    """Общее подключение или сервер MCP доступен учётке; личным строкам правил не бывает — True."""
    return uid is None or is_admin(uid) or _open(uid, kind, item_id)


def tool_allowed(uid: int | None, sid: int, tool: str) -> bool:
    """Инструмент сервера MCP: доступ к серверу и правило инструмента (без правила — как сервер)."""
    if uid is None or is_admin(uid):
        return True
    return _open(uid, "mcp", sid, tool)


def shared_filter(uid: int | None, kind: str, column: str) -> tuple[str, tuple]:
    """SQL-условие для WHERE: строка с id `column` (выражение из кода, не из запроса) личная или общая с доступом
    учётки. Администратор и `uid None` — без ограничений."""
    if uid is None or is_admin(uid):
        return "1", ()
    return core.access_predicate(uid, kind, column)


def studio_user(uid: int, sid: int) -> str:
    """Постоянный непрозрачный идентификатор учётки для общего MCP `sid` (`X-Studio-User`): не логин и не id;
    у каждого сервера свой — разные внешние службы не сопоставят одного человека."""
    key = hashlib.sha256(security.derivation_seed().encode()).digest()
    return hmac.new(key, f"studio-user:{sid}:{uid}".encode(), hashlib.sha256).hexdigest()[:32]


# ---- группы ------------------------------------------------------------------------------

def _group_name(name: str) -> str:
    try:
        return core.group_name(name)
    except ValueError as exc:
        raise _bad("name", str(exc)) from None


def groups() -> list[dict]:
    rows = state.DB.execute(
        "SELECT g.id, g.name, g.system_key, m.user_id FROM access_groups g"
        " LEFT JOIN access_group_members m ON m.group_id=g.id ORDER BY g.name COLLATE NOCASE, g.id, m.user_id")
    return core.access_groups(rows)


def user_groups(uid: int) -> list[int]:
    return [r[0] for r in state.DB.execute(
        "SELECT group_id FROM access_group_members WHERE user_id = ? ORDER BY group_id", (uid,))]


def in_system_group(uid: int, key: str) -> bool:
    return state.DB.execute("SELECT 1 FROM access_group_members m JOIN access_groups g ON g.id = m.group_id"
                            " WHERE m.user_id = ? AND g.system_key = ?", (uid, key)).fetchone() is not None


def create_group(name: str) -> dict:
    clean = _group_name(name)
    with state.transaction():
        group = core.access_save_group(state.DB, None, clean, clock.NOW, _bad)
    log.info("группа доступа %d создана", group["id"])
    return group


def rename_group(gid: int, name: str) -> dict:
    clean = _group_name(name)
    with state.transaction():
        group = core.access_save_group(state.DB, gid, clean, clock.NOW, _bad)
    log.info("группа доступа %d переименована", gid)
    return group


def delete_group(gid: int) -> None:
    """Правила с этой группой остаются — без неё; правило без групп — только администраторам."""
    with state.transaction():
        core.access_delete_group(state.DB, gid, _bad)
    log.info("группа доступа %d удалена", gid)


def set_members(gid: int, user_ids: list[int]) -> dict:
    with state.transaction():
        group = core.access_set_members(state.DB, gid, user_ids, _bad)
    log.info("группа доступа %d: участников %d", gid, len(group["members"]))
    return group


# ---- правила -----------------------------------------------------------------------------

def rule(kind: str, item_id: int, tool: str = "") -> list[int] | None:
    """Группы правила; None — правила нет («все пользователи»), [] — только администраторам."""
    rows = state.DB.execute("SELECT g.group_id FROM access_rules r LEFT JOIN access_rule_groups g ON g.rule_id = r.id"
                            " WHERE r.kind = ? AND r.item_id = ? AND r.tool = ? ORDER BY g.group_id", (kind, item_id, tool))
    return core.access_rule_ids(rows)


def set_rule(kind: str, item_id: int, groups: list[int] | None, tool: str = "") -> None:
    """None — снять правило («все пользователи»); список — только этим группам (пустой — администраторам)."""
    with state.transaction():
        if kind not in KINDS:
            raise ValueError(kind)
        count = core.access_set_rule(state.DB, kind, item_id, tool, groups, _bad)
    log.info("доступ %s %d%s: %s", kind, item_id, " (инструмент)" if tool else "",
             "все" if groups is None else f"групп {count}")


def tool_rules(sid: int) -> dict[str, list[int]]:
    rows = state.DB.execute(
        "SELECT r.tool, g.group_id FROM access_rules r LEFT JOIN access_rule_groups g ON r.id=g.rule_id"
        " WHERE r.kind='mcp' AND r.item_id=? AND r.tool!='' ORDER BY r.tool, g.group_id", (sid,))
    return core.access_tools(rows)


def set_tool_rules(sid: int, rules: dict[str, list[int]]) -> None:
    """Полная замена правил инструментов сервера: имени нет в `rules` — правило снято."""
    with state.transaction():
        core.access_set_tools(state.DB, sid, rules, _bad)
    log.info("доступ mcp %d: правил инструментов %d", sid, len(rules))
