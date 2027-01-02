"""Картинки хода: только байты из просьбы, без URL, путей и временных файлов."""

from .limits import IMAGE_COUNT as COUNT, IMAGE_MAX as FILE_MAX, IMAGES_MAX as TOTAL_MAX
from .native import core

MIMES = core.IMAGE_MIMES
mime_of = core.image_mime


def validate(images):
    """Проверка на машине обязательна до передачи картинок в SDK."""
    return core.validate_images(images, COUNT, FILE_MAX, TOTAL_MAX)


async def prompt(text, images):
    """Agent SDK принимает блоки картинки в потоке сообщений пользователя."""
    yield core.image_prompt(text, images)
