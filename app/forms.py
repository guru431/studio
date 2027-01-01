"""Формы разделов «Фото» и «Видео»: тело запроса с пределом, разбор формы с фото — файлом с
устройства или своим фото истории (`source_media_id`) — и чтение своих файлов истории. Формы со
звуком (голосовой ввод, образец голоса) — `audio_form`: тип звука — по части формы, иначе по
расширению имени.

Базы не касается ничего, кроме `history_file` (строка media — с цикла событий); Pillow и файлы —
в asyncio.to_thread."""
import asyncio
import re
from pathlib import Path

from fastapi import HTTPException, Request
from PIL import Image, ImageOps

import auth
from studio_native import core, execute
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
    return await execute(core.form_read_body(request, limit))


def decode(raw: bytes, content_type: str, *, with_mask: bool = False,
           max_upload: int = MAX_UPLOAD) -> tuple[dict, "bytes | None", "bytes | None"]:
    """(поля, фото, маска) формы. Фото — файл `image` или поле `source_media_id` (фото истории):
    форме без файла decode_form отказывает, и тогда она разбирается ещё раз этим полем вместо файла."""
    return core.photo_form(raw, content_type, with_mask, max_upload, decode_form, UploadError, NO_FILE, BRUSH_SOURCE)


def _load(file: Path, limit: int) -> bytes:
    return core.history_picture_file(file, limit, UploadError)


def _fit_history(raw: bytes, max_pixels: int) -> bytes:
    """Фото истории больше max_pixels (картинка ленты — до HISTORY_PIXELS) — сразу к рамке normalize_image
    (≤2048 по стороне и ≤2 Мп, тем же thumbnail и с поворотом по EXIF): её предел — копии модуля
    переводчика, он не меняется, а уменьшенное ею же она оставляет как есть. Прочее — как есть: отказ
    скажет normalize_image. Для asyncio.to_thread."""
    return core.history_picture_fit(raw, max_pixels, HISTORY_PIXELS, Image, ImageOps.exif_transpose)


async def history_file(user_id: int, media_id: str, limit: int = MAX_UPLOAD) -> bytes:
    """Свой файл истории (фото или маска) до limit; чужой, неизвестный и пропавший с шары — 404 gone."""
    return await execute(core.form_history_picture(user_id, media_id, limit))


async def photo(user_id: int, upload: "bytes | None", source_id: "str | None",
                max_pixels: int = MAX_PIXELS) -> "bytes | None":
    """Нормализованное фото задания: файл с устройства или своё фото истории; нет ни того, ни другого — None."""
    return await execute(core.form_photo_input(user_id, upload, source_id, max_pixels))


def audio_type(mime: str, name: str) -> "str | None":
    """Тип звука по заголовку, а пустой или octet-stream — по расширению имени; не звук — None."""
    return core.audio_type(mime or "", name or "", AUDIO_EXT)


def audio_form(raw: bytes, content_type: str, *, max_bytes: int) -> tuple[dict[str, str], bytes, str, str]:
    """(поля, звук части `audio`, её тип, имя файла) multipart-формы; отказ — UploadError (415 — не звук,
    413 — больше max_bytes)."""
    return core.form_audio_parts(raw, content_type, max_bytes=max_bytes)
