"""«Продолжить иначе» (спека 2026-11-25-studio-skills-status-local-models п. 18): у своего сообщения — новый диалог с
историей до него. Переносятся выбранные варианты ответов (`messages.unchosen` = 0) и их вложения — новыми строками
`attachments` со ссылками на те же файлы (`media_id`): файл держит любая из строк (`media.referenced`), удаление
одного диалога его не уносит. Документы знаний больших вложений ветке не копируются — ход заводит их сам
(`knowledge.adopt`). Текст самого сообщения (без текста навыка) и отдельные копии его вложений уходят в поле ввода.

Ветка — диалог-наследник `new_dialog`: подключение, модель, роль, MCP, базы знаний и отметка защищённого источника
(`chats.protected_used`) — как у исходного. Пересказ переносится, если его граница лежит в скопированной истории.
Диалог через Cleaner (предпросмотр или шлюз `cleaner_route`) не ветвится: контексты замен привязаны к диалогу."""
import json
import logging
import uuid

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

import chat
import chat_skills
import cleaner_client
import clock
import connections
import ocr
import operations
import state

CLEANER = "диалог через Cleaner не ветвится: замены Cleaner привязаны к диалогу"
#: столбцы сообщения, которые ветка переносит; запрос и ответ Cleaner (`cleaner_raw`, `cleaner_request`) и живость
#: хода (`alive_at`) принадлежат исходному диалогу
MESSAGE_COLUMNS = ("role", "content", "status", "via", "model", "created", "tools", "reasoning", "reasoning_sec",
                   "error", "todo", "skill", "usage", "gen_ms", "total_ms", "transcript_consent", "applied_parameters")
#: столбцы вложения, которые ветка переносит (тот же файл `media_id`)
ATTACHMENT_COLUMNS = ("kind", "name", "media_id", "text", "chars", "created", "source_transcript_id", "cleaner_used", "artifact_name")

log = logging.getLogger("studio")
router = APIRouter(prefix="/api")


class ForkIn(BaseModel):
    message_id: str = Field(min_length=1, max_length=64)


class CopyIn(ForkIn):
    attachment_ids: list[str] = Field(min_length=1, max_length=chat.ATTACH_MAX)


def _draft_attachments(uid: int, message_id: str, expected: list[str] | None = None) -> list:
    """Копии для поля ввода в транзакции вызывающего. Срок уборки начинается с момента копирования."""
    rows = state.DB.execute("SELECT * FROM attachments WHERE user_id = ? AND message_id = ? ORDER BY created, rowid",
                            (uid, message_id)).fetchall()
    if expected is not None and expected != [a["id"] for a in rows]:
        raise HTTPException(409, {"code": "edit_stale", "message": "диалог изменился — откройте сообщение заново"})
    unread = [a["id"] for a in rows if a["kind"] == "document" and a["text"] is None]
    if unread and ocr.pending(uid, unread):
        raise HTTPException(409, {"code": "not_ready", "message": chat.NOT_READY})
    draft = []
    now = clock.NOW()
    for row in rows:
        item = {**row, "id": uuid.uuid4().hex, "created": now}
        state.DB.execute(
            f"INSERT INTO attachments(id, user_id, {', '.join(ATTACHMENT_COLUMNS)})"
            f" VALUES (?, ?, {', '.join('?' * len(ATTACHMENT_COLUMNS))})",
            (item["id"], uid, *(item[c] for c in ATTACHMENT_COLUMNS)))
        draft.append(chat._attachment_out(item))
    return draft


@router.post("/chats/{chat_id}/copy-attachments", status_code=201)
async def copy_attachments(chat_id: str, body: CopyIn, request: Request):
    """Вставка скопированного запроса. Для каждой вставки нужны свои ещё не отправленные вложения."""
    uid = request.state.user.id
    row = chat.unprotected(chat._chat_row(uid, chat_id))
    if _through_cleaner(uid, row["connection_id"]):
        raise cleaner_client.refused(CLEANER)
    target = chat._user_turn(chat_id, body.message_id)
    if target["unchosen"]:
        raise chat._gone("такого сообщения нет")
    operations.check(uid)
    state.DB.execute("BEGIN")
    try:
        attachments = _draft_attachments(uid, target["id"], body.attachment_ids)
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    return {"attachments": attachments}


def new_dialog(uid: int, row, *, title: "str | None" = None) -> str:
    """Диалог-наследник `row` (строка `chats` учётки `uid`) без сообщений; итог — его id. Наследует подключение,
    модель, роль, рассуждение, параметры ответа, MCP (набор, выключенные серверы и инструменты), отметку защищённого источника, базы
    знаний и название (`title` — вместо него); «Интернет» — исходный, после защищённого источника — выключен.
    Согласия (`web_consent`, `mcp_file_consent`), закрепление, хранимый пересказ, медиа и паузы — не наследует.
    Синхронно: зовущий держит транзакцию и `operations.check`."""
    chat_id, now = uuid.uuid4().hex, clock.NOW()
    web = 0 if row["protected_used"] else row["web"]
    state.DB.execute(
        "INSERT INTO chats(id, user_id, title, connection_id, model, mcp_model_sid, role_id, thinking, effort, mcp_ids,"
        " mcp_off, mcp_tools_off, protected_used, web, created, updated, seen, project_id, sampling)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (chat_id, uid, row["title"] if title is None else title, row["connection_id"], row["model"],
         row["mcp_model_sid"], row["role_id"], row["thinking"], row["effort"], row["mcp_ids"], row["mcp_off"],
         row["mcp_tools_off"], row["protected_used"], web, now, now, now, row["project_id"], row["sampling"]))
    state.DB.execute("INSERT INTO chat_kbs(chat_id, kb_id) SELECT ?, kb_id FROM chat_kbs WHERE chat_id = ?"
                     " ORDER BY rowid", (chat_id, row["id"]))
    return chat_id


def _through_cleaner(uid: int, conn_id: "int | None") -> bool:
    """Подключение диалога — Cleaner: предпросмотр (`cleaner`) или шлюз (`routed`); и закрытое группами доступа."""
    if conn_id is None:
        return False
    try:
        conn = connections.get(uid, conn_id, gate=False)
    except HTTPException:                            # подключение удалено
        return False
    return conn.cleaner or conn.routed


@router.post("/chats/{chat_id}/fork", status_code=201)
async def fork(chat_id: str, body: ForkIn, request: Request):
    """Ветка от своего сообщения `message_id`: 201 `{chat_id, text, attachments}`. Нет диалога или своего выбранного сообщения —
    404 `gone`; диалог через Cleaner — 409 `cleaner`; документ истории до точки ещё распознаётся — 409 `not_ready`."""
    uid = request.state.user.id
    row = chat._chat_row(uid, chat_id)
    target = chat._user_turn(chat_id, body.message_id)
    if target["unchosen"]:
        raise chat._gone("такого сообщения нет")
    if _through_cleaner(uid, row["connection_id"]):
        raise cleaner_client.refused(CLEANER)
    point = (target["created"], target["rowid"])
    unread = [r["id"] for r in state.DB.execute(
        "SELECT a.id FROM attachments a JOIN messages m ON m.id = a.message_id WHERE m.chat_id = ? AND m.unchosen = 0"
        " AND (m.created, m.rowid) < (?, ?) AND a.kind = 'document' AND a.text IS NULL", (chat_id, *point))]
    if ocr.pending(uid, unread):
        raise HTTPException(409, {"code": "not_ready", "message": chat.NOT_READY})
    operations.check(uid)
    # дальше без await: строки ветки — одной транзакцией
    state.DB.execute("BEGIN")
    try:
        draft = _draft_attachments(uid, target["id"])
        new = new_dialog(uid, row)
        rows = state.DB.execute(
            f"SELECT id, generation_origin, {', '.join(MESSAGE_COLUMNS)} FROM messages WHERE chat_id = ? AND unchosen = 0"
            " AND (created, rowid) < (?, ?) ORDER BY created, rowid", (chat_id, *point)).fetchall()
        ids = {}
        for m in rows:
            ids[m["id"]] = uuid.uuid4().hex
            state.DB.execute(
                f"INSERT INTO messages(id, chat_id, generation_origin, {', '.join(MESSAGE_COLUMNS)})"
                f" VALUES (?, ?, ?, {', '.join('?' * len(MESSAGE_COLUMNS))})",
                (ids[m["id"]], new, m["generation_origin"] or m["id"], *(m[c] for c in MESSAGE_COLUMNS)))
        summary_upto = ids.get(row["summary_upto"])
        if row["summary"] is not None and summary_upto is not None:
            state.DB.execute("UPDATE chats SET summary = ?, summary_upto = ?, summary_at = ? WHERE id = ?",
                             (row["summary"], summary_upto, row["summary_at"], new))
        if ids:
            marks = ", ".join("?" * len(ids))
            attachments = {}
            for a in state.DB.execute(
                    f"SELECT id, message_id, {', '.join(ATTACHMENT_COLUMNS)} FROM attachments WHERE message_id IN ({marks})"
                    " ORDER BY created, rowid", tuple(ids)).fetchall():
                attachments[a["id"]] = uuid.uuid4().hex
                state.DB.execute(
                    f"INSERT INTO attachments(id, user_id, message_id, {', '.join(ATTACHMENT_COLUMNS)})"
                    f" VALUES (?, ?, ?, {', '.join('?' * len(ATTACHMENT_COLUMNS))})",
                    (attachments[a["id"]], uid, ids[a["message_id"]], *(a[c] for c in ATTACHMENT_COLUMNS)))
            for message in rows:
                if not attachments or not message["tools"]:
                    continue
                steps = json.loads(message["tools"])
                changed = False
                for step in steps:
                    if not isinstance(step, dict) or step.get("kind") != "knowledge":
                        continue
                    for hit in step.get("hits") or []:
                        ref = hit.get("id", "").split(":") if isinstance(hit, dict) else []
                        if len(ref) == 3 and ref[0] == "attachment" and ref[1] in attachments:
                            hit["id"] = f"attachment:{attachments[ref[1]]}:{ref[2]}"
                            changed = True
                if changed:
                    state.DB.execute("UPDATE messages SET tools = ? WHERE id = ?",
                                     (json.dumps(steps, ensure_ascii=False), ids[message["id"]]))
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    log.info("чат %s: ветка %s, сообщений %d", chat_id[:8], new[:8], len(rows))
    return {"chat_id": new, "text": chat_skills.human(target), "attachments": draft}
