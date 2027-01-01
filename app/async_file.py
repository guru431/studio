"""Release files and subprocess pipes on cancellation."""
from contextlib import asynccontextmanager

from studio_native import core, execute, stream


async def communicate(proc, timeout):
    """Собрать stdout и stderr утилиты, при отмене закрыть оба канала до выхода из цикла."""
    return await execute(core.process_communicate(proc, timeout))


async def file_io(fn, *args, dispose=None):
    """При отмене дождаться закрытия файла в потоке, прежде чем продолжить уборку."""
    return await execute(core.file_run_blocking(fn, args, dispose))


_reader = asynccontextmanager(stream)


def reading(path):
    return _reader(core.file_open_context(path))


def discard_summed(result):
    result[0].close()
