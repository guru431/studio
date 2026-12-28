"""Приём вложений диалога, повторное распознавание и уборка."""
import asyncio
import chat_projects
import cleaner_route
import clock
import documents
import mcp_client
import media
import ocr_render
import operations
import protected_policy
import sections
import state
import uuid
from studio_native import core
from chat_core import _gone
from chat_limits import DOC_MIME, IMAGE_SUFFIXES, NO_OCR, ORPHAN_SEC, SOME_SCANS, SWEEP_SEC, log
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from image_upload import MAX_UPLOAD, UploadError, normalize_image
from pathlib import PurePosixPath

router = APIRouter()


def _layer_text(layer: list[tuple[str, bool]], reader) -> str:
    """Текст слоя PDF без «Распознавания» через сервер; страницы-сканы (`ocr_render.is_scan`), и когда это
    только часть страниц, — отказ 422 `scan`, как у переводчика: иначе модель молча получила бы документ без
    них. Пустая страница без картинки — не скан."""
    try:
        wanted, text = core.chat_layer(layer, documents.TEXT_MAX_CHARS)
    except ValueError:
        raise documents.DocumentError(documents.TOO_LONG) from None
    if wanted:
        if wanted == len(layer):
            words = NO_OCR if reader is None else sections.unlisted(reader[0])
        else:
            words = SOME_SCANS.format(wanted, len(layer)) + (
                " — подключите «Сканы» в настройках" if reader is None
                else f"; {sections.unlisted(reader[0])}")
        raise HTTPException(422, {"code": "scan", "message": words})
    if not text:
        raise documents.DocumentError(documents.SCAN)
    return text


def _is_photo(data: bytes) -> bool:
    """PNG, JPEG или WebP по первым байтам: `.jfif`, фото без расширения или с чужим (не документа)."""
    return core.chat_photo_header(data)


@router.post("/attachments", status_code=201)
async def upload_attachment(request: Request):
    """Картинка (PNG, JPEG, WebP по расширению или по первым байтам — нормализуется до PNG) или документ (текст —
    сразу); файл — в media.
    К сообщению вложение привязывает ход. PDF со страницами без текстового слоя при подключении раздела
    «Распознавание» через сервер — документ распознавания (`ocr` в ответе), текст вложения допишет он."""
    import ocr
    uid = request.state.user.id
    chat_id = request.headers.get("x-studio-chat")
    dialog = cleaner_route.chat_connection(uid, chat_id) if chat_id is not None else None
    protected = cleaner_route.dialog_routed(uid, dialog)
    text, scan, reader = None, None, None
    try:
        name, data = await documents.read_upload(request)
        suffix = PurePosixPath(name.lower()).suffix
        if suffix in IMAGE_SUFFIXES or (suffix not in documents.SUFFIXES and _is_photo(data)):
            if len(data) > MAX_UPLOAD:
                raise UploadError(f"фото должно быть не больше {MAX_UPLOAD >> 20} МиБ", 413)
            kind, mime, body = "image", "image/png", await asyncio.to_thread(normalize_image, data)
            download = PurePosixPath(name).stem + ".png"
        else:
            reader = sections.default(uid, "ocr") if suffix == ".pdf" else None
            if reader is not None and reader[0].proxied:
                text, scan = ocr.plan_pages(await asyncio.to_thread(ocr_render.pdf_scan_pages, data))
            elif suffix == ".pdf":
                text = _layer_text(await asyncio.to_thread(ocr_render.pdf_layer_pages, data), reader)
            else:
                text = await asyncio.to_thread(documents.extract, name, data)
            kind, mime, body, download = "document", DOC_MIME[suffix], data, name
    except documents.DocumentError as e:
        message = str(e)
        if message == documents.SCAN:                # подключение «Распознавания» есть, но адрес убран из списка
            message = NO_OCR if reader is None else sections.unlisted(reader[0])
        raise HTTPException(e.status, {"code": "document", "message": message}) from None
    except UploadError as e:
        raise HTTPException(e.status, {"code": "image", "message": str(e)}) from None
    if scan is not None:
        if chat_id is not None:
            protected |= cleaner_route.dialog_routed(uid, cleaner_route.chat_connection(uid, chat_id))
        cleaner_route.refuse_ocr(reader[0], protected or chat_id is None)
    operations.check(uid)
    try:
        media_id = await media.save_async(uid, body, mime, download, thumb=kind == "image")
    except media.StorageError as e:
        raise HTTPException(503, {"code": "storage", "message": str(e)}) from None
    att_id = uuid.uuid4().hex
    out = core.dialog_add_upload(state.DB, uid, att_id, (kind, name, media_id), text, clock.NOW(), protected)
    if scan is not None:
        conn, model = reader
        try:
            if chat_id is not None and not protected:
                protected = cleaner_route.dialog_routed(uid, cleaner_route.chat_connection(uid, chat_id))
                if protected:
                    core.dialog_flag_upload(state.DB, att_id)
            sid = ocr.create(uid, conn, model, name, origin="chat", source_media_id=media_id, pages=scan,
                             attachment_id=att_id)
        except HTTPException:                        # скан не поставлен в очередь — вложения нет
            await _drop_attachments([{"id": att_id, "user_id": uid, "media_id": media_id}])
            raise
        ocr.kick(uid)
        out["ocr"] = {"id": sid, "pages": sum(p["state"] == "waiting" for p in scan)}
        log.info("вложение %s: скан, %d стр. на распознавание (%s)", att_id[:8], out["ocr"]["pages"], sid[:8])
    else:
        log.info("вложение %s: %s, %d знаков", att_id[:8], kind, out["chars"])
    return out


async def _drop_attachments(rows) -> int:
    """Строки неотправленных вложений и их файлы (кроме тех, на что ссылается другая запись);
    вложение, которое за это время ушло в ход, остаётся. Итог — сколько удалено."""
    dropped = 0
    for row in rows:
        if core.dialog_drop_upload(state.DB, row["id"]) != 1:
            continue
        dropped += 1
        if not media.referenced(row["user_id"], row["media_id"]):
            await media.delete_async(row["user_id"], row["media_id"])
    return dropped


@router.delete("/attachments/{att_id}", status_code=204)
async def delete_attachment(att_id: str, request: Request):
    """Крестик на вложении, которое ещё не отправили; отправленное — часть сообщения (409). Скан, который ещё
    распознаётся (ход отклонили после загрузки), — отменяется: документ остаётся в «Распознавании»."""
    import ocr
    uid = request.state.user.id
    row = core.dialog_find_upload(state.DB, att_id, uid)
    if row is None:
        raise _gone("такого вложения нет")
    if row["message_id"] is not None:
        raise HTTPException(409, {"code": "sent", "message": "вложение уже отправлено"})
    for scan_id in ocr.pending(uid, [att_id]):
        await ocr.request_cancel(uid, scan_id)
    await _drop_attachments([row])
    return Response(status_code=204)


@router.post("/attachments/{att_id}/ocr", status_code=202)
async def rescan_attachment(att_id: str, request: Request):
    """«Распознать заново» вложения, чей скан не распознан (или распознан не весь): тот же документ — снова в
    очередь (`ocr.retry`), текст вложения — его новый итог; ход с этим вложением в истории ждёт его."""
    import ocr
    uid = request.state.user.id
    scans = core.dialog_rescan(state.DB, uid, att_id)
    if scans is None:
        raise _gone("такого вложения нет")
    if not scans:
        raise _gone("скана этого вложения больше нет")
    scan = scans[0]
    ocr.retry(uid, scan["id"])
    ocr.kick(uid)
    return {"ocr": {"id": scan["id"]}}


async def sweep_attachments() -> None:
    """Неотправленные вложения старше ORPHAN_SEC (вкладку закрыли с прикреплённым файлом) — прочь. Так же —
    диалоги без сообщений и без названия старше ORPHAN_SEC: первый ход не прошёл, а страница не успела убрать
    созданный под него диалог (вкладку закрыли, окно подтверждения отменили)."""
    rows = core.dialog_sweep_uploads(state.DB, clock.NOW, ORPHAN_SEC)
    if rows and (count := await _drop_attachments(rows)):
        log.info("уборка: удалено неотправленных вложений — %d", count)
    count = core.dialog_sweep_empty(state.DB, clock.NOW() - ORPHAN_SEC)
    if count:
        log.info("уборка: удалено пустых диалогов — %d", count)


async def _sweep() -> None:
    while True:
        try:
            chat_projects.expire(clock.NOW())
            await sweep_attachments()
        except Exception as e:                       # noqa: BLE001 — уборка не должна вставать
            log.warning("уборка вложений: сбой (%s)", type(e).__name__)
        await clock.SLEEP(SWEEP_SEC)


def start_sweeper() -> asyncio.Task:
    return asyncio.create_task(_sweep())


def _free_attachments(user_id: int, ids: list[str], *, protected=False, through_cleaner=False) -> list:
    rows = core.dialog_open_uploads(state.DB, user_id, ids, protected, through_cleaner, protected_policy.require_media)
    if rows == "gone":
        raise _gone("вложения нет или оно уже отправлено")
    if rows == "cleaner":
        raise mcp_client.refused("Вложения, защищённые Cleaner, требуют подключения через Cleaner", "cleaner_forced")
    return rows
