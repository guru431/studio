"""Приём вложений диалога, повторное распознавание и уборка."""
import asyncio
import documents
import mcp_client
import ocr_render
import protected_policy
import sections
import state
from studio_native import core, execute
from chat_core import _gone
from chat_limits import DOC_MIME, IMAGE_SUFFIXES, NO_OCR, ORPHAN_SEC, SOME_SCANS, SWEEP_SEC, log
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from image_upload import MAX_UPLOAD, UploadError, normalize_image
from pathlib import PurePosixPath

router = APIRouter()


_layer_text = core.chat_layer_text


_is_photo = core.chat_photo_header


@router.post("/attachments", status_code=201)
async def upload_attachment(request: Request):
    """Картинка (PNG, JPEG, WebP по расширению или по первым байтам — нормализуется до PNG) или документ (текст —
    сразу); файл — в media.
    К сообщению вложение привязывает ход. PDF со страницами без текстового слоя при подключении раздела
    «Распознавание» через сервер — документ распознавания (`ocr` в ответе), текст вложения допишет он."""
    return await execute(core.chat_receive_upload(request))


@router.delete("/attachments/{att_id}", status_code=204)
async def delete_attachment(att_id: str, request: Request):
    """Крестик на вложении, которое ещё не отправили; отправленное — часть сообщения (409). Скан, который ещё
    распознаётся (ход отклонили после загрузки), — отменяется: документ остаётся в «Распознавании»."""
    await execute(core.chat_remove_upload(request.state.user.id, att_id))
    return Response(status_code=204)


@router.post("/attachments/{att_id}/ocr", status_code=202)
async def rescan_attachment(att_id: str, request: Request):
    """«Распознать заново» вложения, чей скан не распознан (или распознан не весь): тот же документ — снова в
    очередь (`ocr.retry`), текст вложения — его новый итог; ход с этим вложением в истории ждёт его."""
    import ocr
    uid = request.state.user.id
    return core.chat_upload_retry(state.DB, uid, att_id, ocr, _gone)


async def sweep_attachments() -> None:
    """Неотправленные вложения старше ORPHAN_SEC (вкладку закрыли с прикреплённым файлом) — прочь. Так же —
    диалоги без сообщений и без названия старше ORPHAN_SEC: первый ход не прошёл, а страница не успела убрать
    созданный под него диалог (вкладку закрыли, окно подтверждения отменили)."""
    await execute(core.chat_sweep_uploads(False))


async def _sweep() -> None:
    await execute(core.chat_sweep_uploads(True))


def start_sweeper() -> asyncio.Task:
    return asyncio.create_task(_sweep())


def _free_attachments(user_id: int, ids: list[str], *, protected=False, through_cleaner=False) -> list:
    rows = core.dialog_open_uploads(state.DB, user_id, ids, protected, through_cleaner, protected_policy.require_media)
    if rows == "gone":
        raise _gone("вложения нет или оно уже отправлено")
    if rows == "cleaner":
        raise mcp_client.refused("Вложения, защищённые Cleaner, требуют подключения через Cleaner", "cleaner_forced")
    return rows
