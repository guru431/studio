"""Release files and subprocess pipes on cancellation."""
import asyncio
from contextlib import asynccontextmanager, suppress


async def communicate(proc, timeout):
    """Собрать stdout и stderr утилиты, при отмене закрыть оба канала до выхода из цикла."""
    try:
        return await asyncio.wait_for(proc.communicate(), timeout)
    except BaseException:
        with suppress(ProcessLookupError):
            proc.kill()
        # В Python 3.14 wait() может вернуться раньше EOF, а потомок может удерживать
        # каналы. У Process нет публичного close(), он есть у транспортов каналов.
        for fd in (1, 2):
            proc._transport.get_pipe_transport(fd).close()
        await proc.wait()
        raise


async def file_io(fn, *args, dispose=None):
    """При отмене дождаться закрытия файла в потоке, прежде чем продолжить уборку."""
    task = asyncio.create_task(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError:
                pass
        if not task.cancelled():
            if task.exception() is None and dispose:
                await file_io(dispose, task.result())
        raise


@asynccontextmanager
async def reading(path):
    stream = await file_io(path.open, "rb", dispose=lambda f: f.close())
    try:
        yield stream
    finally:
        await file_io(stream.close)


def discard_summed(result):
    result[0].close()
