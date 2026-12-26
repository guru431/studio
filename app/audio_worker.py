"""Run the web service's audio operations in the network-isolated media worker."""

import asyncio
import json
import math
from pathlib import Path
import shutil
import sys
import tempfile

import audio
import media_spool


SOCKET = "audio.sock"
DIRECTORY = "audio-tmp"
SLOTS = 2
RESULT_MAX = 1 << 20
PARTS_MAX = 1024
TYPES = {"probe": None, "compress": "mp3", "cut": "mp3", "wav": "wav", "join": "mp3", "concat": "mp3"}
TYPES.update({"speech-" + ext: ext for ext in audio.EXPORTS})
TYPES.update(last_frame="png", concat_video="mp4", dub="mp4", video_check=None,
             original_voice="mp3", vot_voice="wav")
_slots = asyncio.Semaphore(SLOTS)


def clear(root):
    directory = root / DIRECTORY
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(mode=0o700, parents=True)


def _stage(path, sources):
    if not 0 < len(sources) <= PARTS_MAX or sum(p.stat().st_size for p in sources) > media_spool.OUTPUT_MAX:
        raise audio.AudioError()
    remaining = media_spool.OUTPUT_MAX
    for index, source in enumerate(sources):
        with source.open("rb") as original, (path / str(index)).open("wb") as copy:
            while chunk := original.read(min(1 << 20, remaining + 1)):
                if len(chunk) > remaining:
                    raise audio.AudioError()
                copy.write(chunk)
                remaining -= len(chunk)


def _copy_result(path, destination):
    with media_spool.open_regular(path) as source, destination.open("wb") as target:
        remaining = media_spool.OUTPUT_MAX
        while chunk := source.read(min(1 << 20, remaining + 1)):
            if len(chunk) > remaining:
                raise audio.AudioError()
            target.write(chunk)
            remaining -= len(chunk)


async def request(root, operation, sources, destination, options):
    try:
        async with asyncio.timeout(audio.TIMEOUT_SEC + 5), _slots:
            path = Path(tempfile.mkdtemp(dir=root / DIRECTORY, prefix="job-"))
            submitted = accepted = False
            try:
                await audio.file_io(_stage, path, sources)
                reader, writer = await asyncio.open_unix_connection(str(root / SOCKET), limit=RESULT_MAX + 1)
                try:
                    writer.write(json.dumps([path.name, operation, len(sources), options]).encode("ascii") + b"\n")
                    submitted = True
                    await writer.drain()
                    if await reader.readexactly(1) != b"+":
                        raise audio.AudioError()
                    accepted = True
                    result = bytearray()
                    while part := await reader.read(65536):
                        result.extend(part)
                        if len(result) > RESULT_MAX:
                            raise audio.AudioError()
                    if destination is not None:
                        await audio.file_io(_copy_result, path / ("result." + TYPES[operation]), destination)
                    return bytes(result)
                finally:
                    writer.close()
            finally:
                if accepted or not submitted:
                    await audio.file_io(shutil.rmtree, path, True)
    except TimeoutError:
        raise audio.AudioError("запись обрабатывается слишком долго") from None
    except (OSError, EOFError, NotImplementedError):
        raise audio.AudioError("обработка звука недоступна") from None


def _job(root, message):
    name, operation, count, options = json.loads(message)
    if not (isinstance(name, str) and name.startswith("job-") and name[4:].isascii()
            and name[4:].replace("_", "").isalnum()):
        raise ValueError("audio job")
    if operation not in TYPES or type(count) is not int or not 0 < count <= PARTS_MAX:
        raise ValueError("audio operation")
    if operation == "concat_video" and count != 2:
        raise ValueError("video inputs")
    if operation not in {"join", "concat", "concat_video", "dub"} and count != 1:
        raise ValueError("audio inputs")
    expected = {"start", "length"} if operation in {"cut", "wav"} else set()
    if operation.startswith("speech-"):
        expected = {"speed"}
    if operation == "dub":
        expected = {"cues", "duration", "mix", "volume"}
    if not isinstance(options, dict) or set(options) != expected:
        raise ValueError("audio options")
    if operation == "dub":
        audio.validate_dub(options, count)
    elif operation.startswith("speech-"):
        speed = options["speed"]
        if type(speed) not in (int, float) or not 0.5 <= speed <= 2:
            raise ValueError("audio speed")
    elif options:
        start, length = options["start"], options["length"]
        if start is None and operation == "wav":
            start = 0
        if (type(start) not in (int, float) or type(length) not in (int, float)
                or not math.isfinite(start) or not math.isfinite(length) or not 0 <= start or not 0 < length):
            raise ValueError("audio timing")
    folder = root / DIRECTORY / name
    if folder != folder.resolve() or not folder.is_dir():
        raise ValueError("audio directory")
    sources = [folder / str(i) for i in range(count)]
    if any(source.is_symlink() or not source.is_file() for source in sources):
        raise ValueError("audio input")
    ext = TYPES[operation]
    return folder, operation, sources, folder / ("result." + ext) if ext else None, options


async def _serve_job(root, binary, reader):
    folder, operation, sources, destination, options = _job(root, await reader.readline())
    sandbox = Path(__file__).with_name("media_sandbox.py")

    async def run(argv):
        return await audio._run([sys.executable, str(sandbox), str(folder), "--audio", binary, *argv[1:]])

    work = asyncio.create_task(audio.transcode(operation, sources, destination, runner=run, **options))
    disconnected = asyncio.create_task(reader.read(1))
    ready = False
    try:
        await asyncio.wait((work, disconnected), return_when=asyncio.FIRST_COMPLETED)
        if disconnected.done():
            return
        data = work.result()
        if len(data) > RESULT_MAX:
            raise audio.AudioError()
        ready = True
        return data
    finally:
        work.cancel()
        disconnected.cancel()
        await asyncio.gather(work, disconnected, return_exceptions=True)
        if not ready or not disconnected.cancelled():
            await audio.file_io(shutil.rmtree, folder, True)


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
