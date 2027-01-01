"""Обязательное расширение Rust для сервера и воркеров Studio."""
from importlib.util import find_spec

if find_spec(__name__ + "._core") is None:
    raise ImportError("Нет ядра Studio. Выполните python app/studio_native/build.py")

from . import _core as core

if core.API != 20:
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


async def stream(operation):
    """Поток Rust с поддержкой anext, aclose, отмены ожидания и исключений потребителя."""
    pending, value = operation.start()
    while pending:
        try:
            if operation.emitting:
                value = yield value
            else:
                value = await value
        except BaseException as error:
            value, failed = error, True
        else:
            failed = False
        pending, value = operation.resume(value, failed)


async def within(context, operation, *args):
    """Контекст Python открыт до завершения или отмены вложенной операции Rust."""
    async with context as item:
        return await execute(operation(item, *args))


async def scoped(context, call, *args):
    """Создать ожидание лишь после входа в семафор или таймаут текущей задачи."""
    async with context:
        return await call(*args)
