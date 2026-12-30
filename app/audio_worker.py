"""Run the web service's audio operations in the network-isolated media worker."""

import asyncio
from pathlib import Path
import shutil
import sys
import tempfile

import audio
import media_spool
from studio_native import core, execute


SOCKET = "audio.sock"
DIRECTORY = "audio-tmp"
SLOTS = 2
RESULT_MAX = 1 << 20
PARTS_MAX = 1024
TYPES = core.audio_operations(audio.EXPORTS)
_slots = asyncio.Semaphore(SLOTS)


def clear(root):
    core.recording_clear_worker(root / DIRECTORY, shutil.rmtree)


async def request(root, operation, sources, destination, options):
    try:
        async with asyncio.timeout(audio.TIMEOUT_SEC + 5), _slots:
            path = Path(tempfile.mkdtemp(dir=root / DIRECTORY, prefix="job-"))
            transfer = core.AudioTransfer(path, operation, RESULT_MAX, audio.AudioError)
            try:
                return await execute(core.audio_send_worker(transfer, str(root / SOCKET), sources, destination, options))
            finally:
                if transfer.cleanup:
                    await audio.file_io(shutil.rmtree, path, True)
    except TimeoutError:
        raise audio.AudioError("запись обрабатывается слишком долго") from None
    except (OSError, EOFError, NotImplementedError):
        raise audio.AudioError("обработка звука недоступна") from None


def _job(root, message):
    return core.audio_worker_job(root / DIRECTORY, message, TYPES, PARTS_MAX)


async def _serve_job(root, binary, reader):
    folder, operation, sources, destination, options = _job(root, await reader.readline())
    sandbox = Path(__file__).with_name("media_sandbox.py")

    async def run(argv):
        return await audio._run(core.audio_sandbox(sys.executable, sandbox, folder, binary, argv))

    work = asyncio.create_task(audio.transcode(operation, sources, destination, runner=run, **options))
    disconnected = asyncio.create_task(reader.read(1))
    return await execute(core.audio_receive_worker(work, disconnected, folder))


async def start(root):
    binary = shutil.which(audio.FFMPEG)
    if not binary:
        return None
    path = root / SOCKET
    path.unlink(missing_ok=True)
    slots = asyncio.Semaphore(SLOTS)

    async def serve(reader, writer):
        started = False
        try:
            async with asyncio.timeout(audio.TIMEOUT_SEC), slots:
                data = await _serve_job(root, binary, reader)
                if data is not None:
                    started = True
                    writer.write(b"+" + data)
                    await writer.drain()
        except (audio.AudioError, EOFError, OSError, ValueError, TypeError, OverflowError):
            if not started:
                writer.write(b"-")
        finally:
            writer.close()

    server = await asyncio.start_unix_server(serve, str(path), limit=4096)
    path.chmod(0o600)
    return server
