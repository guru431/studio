"""Bounded, memory-only multipart image input of the studio page.

Копия llm_routers srvllm/deploy/services/image_upload.py на 2026-10-19: переводчик API картинок
на srvllm держит свою. Студия нормализует фото до PNG раньше шлюза, и её пределы не шире
пределов переводчика — иначе фото, принятое здесь, отказал бы шлюз."""
import asyncio
import io
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

import upload_parts
from studio_native import core

MAX_UPLOAD = 10 * 1024 * 1024
MAX_BODY = MAX_UPLOAD + 128 * 1024
MAX_PIXELS = 16_000_000
#: Video input (спека 2026-10-19-srvllm-studio-video, раздел 1): картинка до 20 МБ — фото
#: телефона в режиме 48–50 Мп; JPEG такого размера декодируется сразу уменьшенным (draft).
VIDEO_UPLOAD = 20 * 1024 * 1024
VIDEO_PIXELS = 50_000_000
VIDEO_FIELDS = ("input_reference",)
IMAGE_FIELDS = ("image", "image[]")


class UploadError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def decode_form(raw, content_type, *, extra_files=None, file_fields=IMAGE_FIELDS, max_upload=MAX_UPLOAD):
    parts = upload_parts.parse(raw, content_type, f"файлом {file_fields[0]}", UploadError)
    try:
        return core.image_fields(upload_parts.decoded(parts), extra_files, file_fields, max_upload, MAX_UPLOAD)
    except ValueError as exc:
        raise UploadError(*exc.args) from None


def normalize_image(raw, max_pixels=MAX_PIXELS, *, fit=True):
    """Decode before queueing; strip metadata and apply EXIF orientation."""
    limit = f"{max_pixels // 1_000_000} Мп"
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as image:
                if image.format not in ("PNG", "JPEG", "WEBP", "BMP") or image.width * image.height > max_pixels:
                    raise UploadError(f"нужен PNG, JPEG или WebP не больше {limit}")
                if fit and image.format == "JPEG" and image.width * image.height > MAX_PIXELS:
                    image.draft("RGB", (2048, 2048))   # декодер сразу уменьшает в 2–8 раз
                image.load()
                image = ImageOps.exif_transpose(image).convert("RGB")
                # The graph rescales to the selected output size. Bound normalized memory too.
                if fit:
                    image.thumbnail(core.thumbnail_size(*image.size))
                image.info.clear()
                output = io.BytesIO()
                image.save(output, format="PNG")
                return output.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning):
        raise UploadError(f"не удалось прочитать фото: нужен PNG, JPEG или WebP до {limit}") from None


def image_size(raw):
    with Image.open(io.BytesIO(raw)) as image:
        return image.size


def prepare_mask(raw, source):
    """A nonempty grayscale PNG matching the normalized source, without resizing."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as image:
                if image.format != "PNG" or image.size != image_size(source):
                    raise UploadError("маска должна быть PNG того же размера, что исходное фото")
                mask = image.convert("L")
                if mask.getextrema()[1] == 0:
                    raise UploadError("выделите кистью область для изменения")
                mask.info.clear()
                output = io.BytesIO()
                mask.save(output, format="PNG")
                return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        if isinstance(error, UploadError):
            raise
        raise UploadError("не удалось прочитать маску") from None


def restrict_edit(source, edited, mask):
    """Preserve decoded source pixels wherever the selection is black."""
    with Image.open(io.BytesIO(source)) as original, Image.open(io.BytesIO(edited)) as result, \
            Image.open(io.BytesIO(mask)) as selection:
        original = original.convert("RGB")
        result = result.convert("RGB")
        if result.size != original.size:
            result = result.resize(original.size, Image.Resampling.LANCZOS)
        merged = Image.composite(result, original, selection.convert("L"))
        output = io.BytesIO()
        merged.save(output, format="PNG")
        return output.getvalue()


async def read_image_form(request, *, extra_files=None, file_fields=IMAGE_FIELDS, max_upload=MAX_UPLOAD,
                          max_pixels=MAX_PIXELS):
    raw = bytearray()
    limit = max_upload + (MAX_BODY - MAX_UPLOAD) + (MAX_UPLOAD if extra_files is not None else 0)
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > limit:
            raise UploadError("слишком большое тело запроса", 413)
    fields, image = decode_form(bytes(raw), request.headers.get("content-type", ""), extra_files=extra_files,
                                file_fields=file_fields, max_upload=max_upload)
    return fields, await asyncio.to_thread(normalize_image, image, max_pixels)


async def read_video_form(request):
    """Картинка ролика (`input_reference`, до 20 МБ и 50 Мп) и поля формы."""
    return await read_image_form(request, file_fields=VIDEO_FIELDS, max_upload=VIDEO_UPLOAD,
                                 max_pixels=VIDEO_PIXELS)
