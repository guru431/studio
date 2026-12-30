"""Источники «Знаний» под ответом «Чата» (спека 2026-11-25, п. 28): шаг `knowledge` (и `knowledge_search`, и
автоматический блок `auto`) несёт `hits: [{doc, n, id}]`. Страница получает текст куска из базы знаний или из
исходного вложения с проверкой доступа (`knowledge.chunk`). Журнал маршрут не пишет."""

from fastapi import APIRouter, HTTPException, Request

import chat
import knowledge
import state
from studio_native import core

GONE = "кусок недоступен: документ изменён, удалён или закрыт"

router = APIRouter(prefix="/api")


@router.get("/chats/{chat_id}/messages/{message_id}/sources/{step}/{n}")
async def source(chat_id: str, message_id: str, step: int, n: int, request: Request):
    return core.chat_source_chunk(state.DB, request.state.user.id, chat_id, message_id, step, n)
