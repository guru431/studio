"""Список диалогов «Чата» (спека 2026-11-25-studio-skills-status-local-models, п. 23): метки строки и взгляд на диалог.

- `marks` — «идёт ответ» (`busy`), «ждёт ответа» (`asking`) и «не прочитано» (`unread`) по последнему выбранному сообщению каждого диалога
  учётки, одним запросом. `busy` — оно `streaming` и идёт через сервер или его ещё читает вкладка (`chat._alive`).
  `unread` — ответ кончился (не `streaming`) позже последнего взгляда (`chats.updated > chats.seen`); `seen` NULL —
  строка, вставленная прежним кодом после шага 82 (шаг сам ставит `seen = updated`): не «не прочитано».
- `POST /api/chats/{id}/seen` — страница открыла диалог: `chats.seen` = сейчас; чужой или в корзине — 404 `gone`.
  От взгляда же отсчитывается напоминание о ждущей карточке (`chat_pending.remind`).
- Закрепление — `PATCH /api/chats/{id}` `{pinned}` (`chat.patch_chat`), порядок групп — на странице."""
from fastapi import APIRouter, Request
from fastapi.responses import Response

import chat
import clock
import state

router = APIRouter(prefix="/api")


def marks(row) -> dict:
    """Метки по последнему выбранному сообщению, прочитанному вместе с диалогом."""
    busy = row["status"] == "streaming" and (row["via"] == "server" or chat._alive(row))
    asking = bool(row["asking"])
    unread = (not asking and row["seen"] is not None and row["role"] == "assistant"
              and row["status"] != "streaming" and row["updated"] > row["seen"])
    return {"busy": busy, "asking": asking, "unread": unread}


@router.post("/chats/{chat_id}/seen", status_code=204)
async def seen(chat_id: str, request: Request):
    uid = request.state.user.id
    chat._chat_row(uid, chat_id)
    state.DB.execute("UPDATE chats SET seen = ? WHERE id = ? AND user_id = ?", (clock.NOW(), chat_id, uid))
    return Response(status_code=204)
