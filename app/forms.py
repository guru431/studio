"""Формы разделов «Фото» и «Видео»: тело запроса с пределом, разбор формы с фото — файлом с
устройства или своим фото истории (`source_media_id`) — и чтение своих файлов истории. Формы со
звуком (голосовой ввод, образец голоса) — `audio_form`: тип звука — по части формы, иначе по
расширению имени.

Базы не касается ничего, кроме `history_file` (строка media — с цикла событий); Pillow и файлы —
в asyncio.to_thread."""
import asyncio
import io
import re
from pathlib import Path

from fastapi import HTTPException, Request
from PIL import Image, ImageOps

import auth
import upload_parts
from studio_native import core
import media
from image_upload import IMAGE_FIELDS, MAX_PIXELS, MAX_UPLOAD, UploadError, decode_form, normalize_image

MEDIA_ID_RE = re.compile(r"[0-9a-f]{32}")
#: фото истории как исходник — до пределов картинки ленты (images.RESULT_MAX, images.RESULT_PIXELS;
#: images импортирует этот модуль, сверяет тест)
HISTORY_MAX = 50 * 1024 * 1024
HISTORY_PIXELS = 4096 * 4096
#: отказ decode_form форме без файла фото — тогда фото может прийти полем source_media_id
NO_FILE = f"нужен файл {IMAGE_FIELDS[0]} (PNG, JPEG или WebP)"
BRUSH_SOURCE = "для правки кистью нужно исходное фото"
STORAGE = {"code": "storage", "message": "хранилище недоступно"}
#: расширение имени → тип звука, когда браузер его не назвал (пусто или application/octet-stream)
AUDIO_EXT = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".mp4": "audio/mp4", ".wav": "audio/wav", ".ogg": "audio/ogg",
             ".opus": "audio/ogg", ".webm": "audio/webm", ".flac": "audio/flac", ".aac": "audio/aac",
             ".mov": "video/quicktime"}
NOT_AUDIO = "запись — звук: mp3, m4a, wav, ogg, webm, flac или видео с дорожкой звука"
FIELD_MAX = 128 * 1024


async def read_body(request: Request, limit: int) -> bytes:
    raw = core.BoundedBody(limit)
    async for chunk in request.stream():
        if not raw.append(chunk):
            raise HTTPException(413, {"code": "too_big", "message": "слишком большое тело запроса"})
    auth.recheck(request)
    return raw.take()


def decode(raw: bytes, content_type: str, *, with_mask: bool = False,
           max_upload: int = MAX_UPLOAD) -> tuple[dict, "bytes | None", "bytes | None"]:
    """(поля, фото, маска) формы. Фото — файл `image` или поле `source_media_id` (фото истории):
    форме без файла decode_form отказывает, и тогда она разбирается ещё раз этим полем вместо файла."""
    extra = {} if with_mask else None
    try:
        fields, image = decode_form(raw, content_type, extra_files=extra, max_upload=max_upload)
    except UploadError as e:
        if str(e) != NO_FILE:
            raise
        extra = {} if with_mask else None
        try:
            fields, source = decode_form(raw, content_type, extra_files=extra, file_fields=("source_media_id",))
        except UploadError:
            if extra and "mask" in extra:
                raise UploadError(BRUSH_SOURCE, 422) from None
            raise e from None                   # ни файла, ни фото истории
        image = None
    else:
        source = None
    try:
        return core.photo_fields(fields, source), image, (extra or {}).get("mask")
    except ValueError as exc:
        raise UploadError(str(exc)) from None


def _load(file: Path, limit: int) -> bytes:
    if file.stat().st_size > limit:
        raise UploadError(f"фото должно быть непустым и не больше {limit // (1024 * 1024)} МиБ", 413)
    return file.read_bytes()


def _fit_history(raw: bytes, max_pixels: int) -> bytes:
    """Фото истории больше max_pixels (картинка ленты — до HISTORY_PIXELS) — сразу к рамке normalize_image
    (≤2048 по стороне и ≤2 Мп, тем же thumbnail и с поворотом по EXIF): её предел — копии модуля
    переводчика, он не меняется, а уменьшенное ею же она оставляет как есть. Прочее — как есть: отказ
    скажет normalize_image. Для asyncio.to_thread."""
    try:
        with Image.open(io.BytesIO(raw)) as picture:
            image = core.picture_history(picture, max_pixels, HISTORY_PIXELS, ImageOps.exif_transpose)
            if image is None:
                return raw
    except (OSError, ValueError, Image.DecompressionBombError):
        return raw
    return core.picture_encoded(image, "PNG", {"compress_level": 1})


async def history_file(user_id: int, media_id: str, limit: int = MAX_UPLOAD) -> bytes:
    """Свой файл истории (фото или маска) до limit; чужой, неизвестный и пропавший с шары — 404 gone."""
    if not MEDIA_ID_RE.fullmatch(media_id):
        raise HTTPException(404, media.GONE)
    file = media.path(user_id, media_id)
    try:
        return await asyncio.to_thread(_load, file, limit)
    except FileNotFoundError:
        raise HTTPException(404, media.GONE) from None
    except OSError:
        raise HTTPException(503, STORAGE) from None


async def photo(user_id: int, upload: "bytes | None", source_id: "str | None",
                max_pixels: int = MAX_PIXELS) -> "bytes | None":
    """Нормализованное фото задания: файл с устройства или своё фото истории; нет ни того, ни другого — None."""
    if upload is None and source_id is None:
        return None
    if upload is None:
        # картинка ленты — до HISTORY_MAX и HISTORY_PIXELS: шире пределов фото с устройства
        upload = await asyncio.to_thread(_fit_history, await history_file(user_id, source_id, HISTORY_MAX), max_pixels)
    return await asyncio.to_thread(normalize_image, upload, max_pixels)


def audio_type(mime: str, name: str) -> "str | None":
    """Тип звука по заголовку, а пустой или octet-stream — по расширению имени; не звук — None."""
    return core.audio_type(mime or "", name or "", AUDIO_EXT)


def audio_form(raw: bytes, content_type: str, *, max_bytes: int) -> tuple[dict[str, str], bytes, str, str]:
    """(поля, звук части `audio`, её тип, имя файла) multipart-формы; отказ — UploadError (415 — не звук,
    413 — больше max_bytes)."""
    _, parts = upload_parts.parse(raw, content_type, "записью audio", UploadError)
    try:
        return core.audio_fields(parts, max_bytes, FIELD_MAX, AUDIO_EXT, NOT_AUDIO)
    except ValueError as exc:
        raise UploadError(*exc.args) from None
