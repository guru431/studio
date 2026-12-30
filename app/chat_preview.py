"""Окно HTML и SVG ответа «Чата» (п. 25 спеки 2026-11-25): блок кода ответа открывается в `iframe sandbox` без
`allow-same-origin` по короткоживущему адресу своей учётки. Документ — только в памяти процесса, политику содержимого
задаёт заголовок ответа (не `srcdoc`: унаследованная политика страницы сломала бы встроенные скрипты блока, а `'self'`
остался бы достижим). Сеть закрыта тремя слоями: CSP ответа (`default-src 'none'`, без `connect-src`), `sandbox` без
`allow-same-origin` (ни cookie, ни страницы Студии) и `default-src 'self'` самой страницы — переход кадра на чужой
адрес запрещён её `frame-src`. В защищённом диалоге окна нет (решение 17). Текст блока в журнал не пишется."""
import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

import chat
import media
import my_files
from studio_native import core, execute

PREVIEW_MAX = media.WEB_PREVIEW_MAX
TTL_SEC = 300
CSP = my_files.WEB_PREVIEW_CSP
TOO_BIG = "блок больше 2 МиБ — в окне не открывается"
#: одно окно на учётку: uid → (токен, digest сессии, id диалога, документ, срок по clock.NOW())
VIEWS: dict[int, tuple] = {}

log = logging.getLogger("studio")
router = APIRouter(prefix="/api")


class PreviewIn(BaseModel):
    kind: Literal["html", "svg"]
    text: str


def _closed() -> HTTPException:
    return HTTPException(404, {"code": "gone", "message": "окно закрыто — откройте его заново"})


@router.post("/chats/{chat_id}/preview", status_code=201)
async def open_preview(chat_id: str, body: PreviewIn, request: Request):
    return core.chat_open_preview(chat_id, body, request)


@router.get("/chats/preview/{token}")
async def preview(token: str, request: Request):
    return core.chat_read_preview(token, request)


@router.get("/chats/{chat_id}/attachments/{attachment_id}/preview")
async def preview_attachment(chat_id: str, attachment_id: str, request: Request):
    return await execute(core.chat_attachment_preview(request.state.user.id, chat_id, attachment_id, request))
