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
    wanted = sum(scan for _, scan in layer)
    if wanted:
        if wanted == len(layer):
            words = NO_OCR if reader is None else sections.unlisted(reader[0])
        else:
            words = SOME_SCANS.format(wanted, len(layer)) + (
                " — подключите «Сканы» в настройках" if reader is None
                else f"; {sections.unlisted(reader[0])}")
        raise HTTPException(422, {"code": "scan", "message": words})
    text = "\n\n".join(t for t, _ in layer if t)     # как documents.extract
    if not text:
        raise documents.DocumentError(documents.SCAN)
    if len(text) > documents.TEXT_MAX_CHARS:
        raise documents.DocumentError(documents.TOO_LONG)
    return text


def _is_photo(data: bytes) -> bool:
    """PNG, JPEG или WebP по первым байтам: `.jfif`, фото без расширения или с чужим (не документа)."""
    return data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")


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
    att_id, chars = uuid.uuid4().hex, len(text or "")
    state.DB.execute("INSERT INTO attachments(id, user_id, message_id, kind, name, media_id, text, chars, created, cleaner_used)"
                     " VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)",
                     (att_id, uid, kind, name, media_id, text, chars, clock.NOW(), protected))
    out ={"id": att_id, "kind": kind, "name": name, "chars": chars, "media_id": media_id}
    if scan is not None:
        conn, model = reader
        try:
            if chat_id is not None and not protected:
                protected = cleaner_route.dialog_routed(uid, cleaner_route.chat_connection(uid, chat_id))
                if protected:
                    state.DB.execute("UPDATE attachments SET cleaner_used = 1 WHERE id = ?", (att_id,))
            sid = ocr.create(uid, conn, model, name, origin="chat", source_media_id=media_id, pages=scan,
                             attachment_id=att_id)
        except HTTPException:                        # скан не поставлен в очередь — вложения нет
            await _drop_attachments([{"id": att_id, "user_id": uid, "media_id": media_id}])
            raise
        ocr.kick(uid)
        out["ocr"] = {"id": sid, "pages": sum(p["state"] == "waiting" for p in scan)}
        log.info("вложение %s: скан, %d стр. на распознавание (%s)", att_id[:8], out["ocr"]["pages"], sid[:8])
    else:
        log.info("вложение %s: %s, %d знаков", att_id[:8], kind, chars)
    return out


async def _drop_attachments(rows) -> int:
    """Строки неотправленных вложений и их файлы (кроме тех, на что ссылается другая запись);
    вложение, которое за это время ушло в ход, остаётся. Итог — сколько удалено."""
    dropped = 0
    for row in rows:
        if state.DB.execute("DELETE FROM attachments WHERE id = ? AND message_id IS NULL", (row["id"],)).rowcount != 1:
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
    row = state.DB.execute("SELECT * FROM attachments WHERE id = ? AND user_id = ?", (att_id, uid)).fetchone()
    if row is None:
        raise _gone("такого вложения нет")
    if row["message_id"] is not None:
        raise HTTPException(409, {"code": "sent", "message": "вложение уже отправлено"})
    for scan_id in ocr.pending(uid, [att_id]):
        await ocr.request_cancel(uid, scan_id)
    await _drop_attachments([row])
    return Response(status_code=204)


def _scan_of(user_id: int, att_id: str):
    """Последний документ распознавания вложения (или None)."""
    return state.DB.execute("SELECT id FROM scans WHERE user_id = ? AND attachment_id = ? AND deleted IS NULL"
                            " ORDER BY created DESC, rowid DESC LIMIT 1", (user_id, att_id)).fetchone()


@router.post("/attachments/{att_id}/ocr", status_code=202)
async def rescan_attachment(att_id: str, request: Request):
    """«Распознать заново» вложения, чей скан не распознан (или распознан не весь): тот же документ — снова в
    очередь (`ocr.retry`), текст вложения — его новый итог; ход с этим вложением в истории ждёт его."""
    import ocr
    uid = request.state.user.id
    if state.DB.execute("SELECT 1 FROM attachments WHERE id = ? AND user_id = ?", (att_id, uid)).fetchone() is None:
        raise _gone("такого вложения нет")
    scan = _scan_of(uid, att_id)
    if scan is None:
        raise _gone("скана этого вложения больше нет")
    ocr.retry(uid, scan["id"])
    ocr.kick(uid)
    return {"ocr": {"id": scan["id"]}}


async def sweep_attachments() -> None:
    """Неотправленные вложения старше ORPHAN_SEC (вкладку закрыли с прикреплённым файлом) — прочь. Так же —
    диалоги без сообщений и без названия старше ORPHAN_SEC: первый ход не прошёл, а страница не успела убрать
    созданный под него диалог (вкладку закрыли, окно подтверждения отменили)."""
    state.DB.execute("DELETE FROM chat_daily_usage WHERE created < ?", (clock.NOW() - 7 * 86400,))
    rows = state.DB.execute("SELECT * FROM attachments WHERE message_id IS NULL AND created < ?",
                            (clock.NOW() - ORPHAN_SEC,)).fetchall()
    if rows and (count := await _drop_attachments(rows)):
        log.info("уборка: удалено неотправленных вложений — %d", count)
    count = state.DB.execute("DELETE FROM chats WHERE title IS NULL AND updated < ? AND NOT EXISTS"
                             " (SELECT 1 FROM messages m WHERE m.chat_id = chats.id)",
                             (clock.NOW() - ORPHAN_SEC,)).rowcount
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
    rows = []
    for att_id in dict.fromkeys(ids):
        row = state.DB.execute("SELECT * FROM attachments WHERE id = ? AND user_id = ? AND message_id IS NULL",
                               (att_id, user_id)).fetchone()
        if row is None:
            raise _gone("вложения нет или оно уже отправлено")
        protected_policy.require_media(user_id, protected, row["media_id"])
        if row["cleaner_used"] and not through_cleaner:
            raise mcp_client.refused("Вложения, защищённые Cleaner, требуют подключения через Cleaner", "cleaner_forced")
        rows.append(row)
    return rows
