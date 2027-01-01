"""Bounded, memory-only multipart image input of the studio page.

Копия llm_routers srvllm/deploy/services/image_upload.py на 2026-10-19: переводчик API картинок
на srvllm держит свою. Студия нормализует фото до PNG раньше шлюза, и её пределы не шире
пределов переводчика — иначе фото, принятое здесь, отказал бы шлюз."""
import warnings

from PIL import Image, ImageOps

from studio_native import core, execute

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
    return core.form_image_parts(raw, content_type, extra_files, file_fields, max_upload)


def normalize_image(raw, max_pixels=MAX_PIXELS, *, fit=True):
    """Decode before queueing; strip metadata and apply EXIF orientation."""
    return core.image_upload_normalize(raw, max_pixels, fit)


image_size = core.image_dimensions


def prepare_mask(raw, source):
    """A nonempty grayscale PNG matching the normalized source, without resizing."""
    return core.image_upload_mask(raw, source)


restrict_edit = core.photo_merge_mask


async def read_image_form(request, *, extra_files=None, file_fields=IMAGE_FIELDS, max_upload=MAX_UPLOAD,
                          max_pixels=MAX_PIXELS):
    return await execute(core.image_read_upload(request, extra_files, file_fields, max_upload, max_pixels))


async def read_video_form(request):
    """Картинка ролика (`input_reference`, до 20 МБ и 50 Мп) и поля формы."""
    return await read_image_form(request, file_fields=VIDEO_FIELDS, max_upload=VIDEO_UPLOAD,
                                 max_pixels=VIDEO_PIXELS)
