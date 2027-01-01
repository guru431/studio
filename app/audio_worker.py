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
    return await execute(core.audio_command_request(root, operation, sources, destination, options))


def _job(root, message):
    return core.audio_worker_job(root / DIRECTORY, message, TYPES, PARTS_MAX)


async def _run(folder, binary, argv):
    sandbox = Path(__file__).with_name("media_sandbox.py")
    return await audio._run(core.audio_sandbox(sys.executable, sandbox, folder, binary, argv))


async def _serve_job(root, binary, reader):
    return await execute(core.audio_serve_recording(root, binary, reader))


async def _serve(root, binary, slots, reader, writer):
    await execute(core.audio_serve_client(root, binary, slots, reader, writer))


async def start(root):
    return await execute(core.worker_open_listener(root, True, _serve))
