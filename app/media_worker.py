"""Run the pinned video tools in the Studio media container, which has no external network interface."""
import asyncio
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import media_spool as spool
import media_library as library
import media_progress
import audio
import audio_worker
import office_preview
import ytdlp_versions
from media_sandbox import restrict, supported
from studio_native import core, execute

TOOLS = Path(os.environ.get("STUDIO_MEDIA_TOOLS", "/opt/studio/video-tools"))
YTDLP = "Downloading_from_YouTube_v21.sh"
FFMPEG = "FFmpeg_Converter_run_v21.sh"
MAX_RUNTIME = 4 * 3600
MAX_RESULTS = 12000
BASE_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}


def version(tool, *args):
    return core.worker_tool_version(tool, args, BASE_ENV, subprocess)


def environment(root):
    if not supported():
        return {"ready": False}
    # Also prove applying the ruleset is permitted by the container's actual security profile.
    pid = os.fork()
    if not pid:
        try:
            restrict(root)
        except OSError:
            os._exit(1)
        os._exit(0)
    _, outcome = os.waitpid(pid, 0)
    return core.worker_probe_tools(not outcome, version, TOOLS, (FFMPEG, YTDLP), Path("/dev/dri/renderD128"))


def download_plan(path, opts, proxy, *, available=spool.LIBRARY_MAX, ytdlp_bin="/usr/local/bin/yt-dlp"):
    tools = TOOLS / "yt-dlp" / YTDLP, shutil.copyfile
    return core.worker_download_plan(path, spool.work(path) / "output", opts, proxy, available, ytdlp_bin, tools)


def partial_files(source, dest, control, limit):
    """Retain only resumable pieces until the original job expires, never as library entries."""
    core.worker_partial_files(source, dest, control, limit)


def download_archives(path, job, entries):
    return core.worker_download_archives(path, job, entries, spool, library)


def archive_limits():
    return core.worker_archive_limits(os.environ)


def track_plan(path, opts, ffmpeg):
    tools = shutil.copyfile, archive_limits, spool.DISK_FLOOR
    return core.worker_tracks(path, opts, ffmpeg, spool, tools)


def edit_plan(path, opts, services, *, ffmpeg_bin="/usr/bin/ffmpeg"):
    return core.worker_edit_setup(path, opts, services, ffmpeg_bin, track_plan, (TOOLS, FFMPEG),
                                  (shutil.copytree, spool.work))


async def proxy_socket(path):
    return await execute(core.worker_proxy_socket(path))


async def job_services(path, proxy, service_key):
    return await execute(core.worker_broker_request(path, (proxy, service_key)))


async def job_allowed(path):
    """True for an active owner, False for a revoked job, None while Studio is offline."""
    return await execute(core.worker_job_allowed(path))


def output_paths(path):
    return core.worker_outputs(path, spool)


prepare_sources = core.worker_prepare_sources


class Job:
    def __init__(self, path):
        core.worker_new_state(self, path, spool, media_progress.Tracker, time.monotonic)

    def save(self):
        core.worker_save(self, spool)

    def output(self, line, stream, index, total):
        core.worker_process_line(self, line, stream, index, total, shutil.disk_usage, time.monotonic)

    async def drain(self, reader, stream, index, total):
        await execute(core.worker_drain_pipe(sys.modules[__name__], self, reader, stream, (index, total)))

    async def run(self, command, env, stream, index, count):
        sandbox = str(Path(__file__).with_name("media_sandbox.py"))
        return await execute(core.worker_run_process(sys.modules[__name__], self, command, env, stream,
                                                     (index, count), sandbox))

    async def process(self):
        await execute(core.worker_process_request(sys.modules[__name__], self))

    async def _process(self, data):
        await execute(core.worker_run_job(
            sys.modules[__name__], self, data, lambda: min(spool.files(self.data / "inputs")).name))


def cleanup(path, data, *, restart=False):
    core.worker_clean_files(path, data, restart, shutil.rmtree)


def reap(root, *, startup=False):
    core.worker_maintain_jobs(sys.modules[__name__], root, startup)


async def main():
    await execute(core.worker_startup(sys.modules[__name__]))


if __name__ == "__main__":
    asyncio.run(main())
