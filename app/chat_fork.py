"""«Продолжить иначе» (спека 2026-11-25-studio-skills-status-local-models п. 18): у своего сообщения — новый диалог с
историей до него. Переносятся выбранные варианты ответов (`messages.unchosen` = 0) и их вложения — новыми строками
`attachments` со ссылками на те же файлы (`media_id`): файл держит любая из строк (`media.referenced`), удаление
одного диалога его не уносит. Документы знаний больших вложений ветке не копируются — ход заводит их сам
(`knowledge.adopt`). Текст самого сообщения (без текста навыка) и отдельные копии его вложений уходят в поле ввода.

Ветка — диалог-наследник `new_dialog`: подключение, модель, роль, MCP, базы знаний и отметка защищённого источника
(`chats.protected_used`) — как у исходного. Пересказ переносится, если его граница лежит в скопированной истории.
Диалог через Cleaner (предпросмотр или шлюз `cleaner_route`) не ветвится: контексты замен привязаны к диалогу."""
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
from studio_native import core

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
    handlers = ocr.pending, clock.NOW, uuid.uuid4, chat._attachment_out
    draft = core.dialog_draft_copies(state.DB, uid, message_id, expected, ATTACHMENT_COLUMNS, handlers)
    if draft == "edit_stale":
        raise HTTPException(409, {"code": "edit_stale", "message": "диалог изменился — откройте сообщение заново"})
    if draft == "not_ready":
        raise HTTPException(409, {"code": "not_ready", "message": chat.NOT_READY})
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
    with state.transaction(nested=False):
        attachments = _draft_attachments(uid, target["id"], body.attachment_ids)
    return {"attachments": attachments}


def new_dialog(uid: int, row, *, title: "str | None" = None) -> str:
    """Диалог-наследник `row` (строка `chats` учётки `uid`) без сообщений; итог — его id. Наследует подключение,
    модель, роль, рассуждение, параметры ответа, MCP (набор, выключенные серверы и инструменты), отметку защищённого источника, базы
    знаний и название (`title` — вместо него); «Интернет» — исходный, после защищённого источника — выключен.
    Согласия (`web_consent`, `mcp_file_consent`), закрепление, хранимый пересказ, медиа и паузы — не наследует.
    Синхронно: зовущий держит транзакцию и `operations.check`."""
    chat_id, now = uuid.uuid4().hex, clock.NOW()
    core.dialog_fork_base(state.DB, uid, row, chat_id, title, now)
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
    with state.transaction(nested=False):
        draft = _draft_attachments(uid, target["id"])
        new = new_dialog(uid, row)
        count = core.dialog_fork_history(state.DB, uid, row, point, new, (MESSAGE_COLUMNS, ATTACHMENT_COLUMNS), uuid.uuid4)
    log.info("чат %s: ветка %s, сообщений %d", chat_id[:8], new[:8], count)
    return {"chat_id": new, "text": chat_skills.human(target), "attachments": draft}
