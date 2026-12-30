"""Обязательное расширение Rust для сервера и воркеров Studio."""
from importlib.util import find_spec

if find_spec(__name__ + "._core") is None:
    raise ImportError("Нет ядра Studio. Выполните python app/studio_native/build.py")

from . import _core as core

if core.API != 17:
    raise ImportError("Пересоберите ядро Studio через app/studio_native/build.py")


async def execute(operation):
    """Ожидания Rust выполняются в той же задаче, включая её контекст и отмену."""
    pending, value = operation.start()
    while pending:
        try:
            value = await value
        except BaseException as error:
            value, failed = error, True
        else:
            failed = False
        pending, value = operation.resume(value, failed)
    return value
