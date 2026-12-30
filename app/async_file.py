"""Release files and subprocess pipes on cancellation."""
from contextlib import asynccontextmanager

from studio_native import core, execute


async def communicate(proc, timeout):
    """Собрать stdout и stderr утилиты, при отмене закрыть оба канала до выхода из цикла."""
    return await execute(core.process_communicate(proc, timeout))


async def file_io(fn, *args, dispose=None):
    """При отмене дождаться закрытия файла в потоке, прежде чем продолжить уборку."""
    return await execute(core.file_run_blocking(fn, args, dispose))


@asynccontextmanager
async def reading(path):
    stream = await file_io(path.open, "rb", dispose=lambda f: f.close())
    try:
        yield stream
    finally:
        await file_io(stream.close)


def discard_summed(result):
    result[0].close()
