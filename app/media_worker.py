"""Run the pinned video tools in the Studio media container, which has no external network interface."""
import asyncio
import hmac
import secrets
import contextlib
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
from media_broker import exchange
from media_sandbox import restrict, supported
from studio_native import core

TOOLS = Path(os.environ.get("STUDIO_MEDIA_TOOLS", "/opt/studio/video-tools"))
YTDLP = "Downloading_from_YouTube_v21.sh"
FFMPEG = "FFmpeg_Converter_run_v21.sh"
MAX_RUNTIME = 4 * 3600
MAX_RESULTS = 12000
BASE_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}


def version(tool, *args):
    try:
        output = subprocess.check_output([tool, *args], env=BASE_ENV, timeout=4, stderr=subprocess.DEVNULL)
        return core.worker_version(output)
    except (OSError, subprocess.SubprocessError):
        return ""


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
    versions = {"ffmpeg": version("ffmpeg", "-version"), "yt-dlp": version("yt-dlp", "--version"),
                "deno": version("deno", "--version"), "vot": version("vot-cli-live", "--version")}
    scripts = (TOOLS / "ffmpeg" / FFMPEG).is_file() and (TOOLS / "yt-dlp" / YTDLP).is_file()
    return core.worker_tools(not outcome, versions, scripts, Path("/dev/dri/renderD128").exists())


def download_plan(path, opts, proxy, *, available=spool.LIBRARY_MAX, ytdlp_bin="/usr/local/bin/yt-dlp"):
    tools = TOOLS / "yt-dlp" / YTDLP, Path(__file__).with_name("media_metadata.py"), sys.executable, shutil.copyfile
    return core.worker_download_plan(path, spool.work(path) / "output", opts, proxy, available, ytdlp_bin, tools)


def partial_files(source, dest, control, limit):
    """Retain only resumable pieces until the original job expires, never as library entries."""
    def copy(file, target, remaining):
        with spool.open_regular(file) as src:
            size = os.fstat(src.fileno()).st_size
            if size > remaining or shutil.disk_usage(dest.parent).free < size + spool.DISK_FLOOR:
                return 0
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with target.open("xb") as out:
                if core.worker_copy_stream(src.read, out.write, (control / "purge").exists, None, 0):
                    raise OSError()
            return size

    core.worker_copy_parts(source, dest, spool.files(source), limit, copy)


def download_archives(path, job, entries):
    def partial(folder):
        partial_files(spool.work(folder) / "partial", spool.work(path) / "output", path, spool.OUTPUT_MAX)

    completed = core.worker_history(path, job, spool.jobs(path.parent), spool.read, spool.status,
                                    lambda folder: (folder / "purge").exists(), partial)
    contents = core.worker_download_records(
        completed, entries, lambda asset: library.file_path(path.parent, job["owner"], asset).is_file())
    return core.worker_archive_files(path, contents)


def archive_limits():
    return core.worker_archive_limits(os.environ)


def track_plan(path, opts, ffmpeg):
    run = path / "run"
    path = spool.work(path)
    inputs = sorted(spool.files(path / "inputs"))
    tools = Path(__file__).with_name("media_unpack.py"), sys.executable, shutil.copyfile, archive_limits, spool.DISK_FLOOR
    return core.worker_track_plan(run, path / "output", inputs, opts, ffmpeg, tools)


def edit_plan(path, opts, services, *, ffmpeg_bin="/usr/bin/ffmpeg"):
    if opts and opts.get("operation"):
        return track_plan(path, opts, ffmpeg_bin)
    run_dir = path / "run"
    shutil.copytree(TOOLS / "ffmpeg", run_dir)
    return core.worker_edit_plan(run_dir, spool.work(path) if opts else None, opts, services, ffmpeg_bin, FFMPEG)


async def proxy_socket(path):
    clients = set()
    service_key = secrets.token_urlsafe(32)

    async def accept(reader, writer):
        task = asyncio.current_task()
        clients.add(task)
        other = None
        try:
            header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
            packet = core.broker_outbound(header, path.name, service_key, hmac.compare_digest)
            if packet is None:
                return
            remote, other = await asyncio.open_unix_connection(path.parent / "egress.sock")
            other.write(packet)
            await other.drain()
            await exchange(reader, writer, remote, other)
        except (OSError, EOFError, TimeoutError, asyncio.LimitOverrunError):
            pass
        finally:
            clients.discard(task)
            if other is not None:
                other.close()
            writer.close()

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    server.tunnels = clients
    server.service_key = service_key
    return server


async def job_services(path, proxy, service_key):
    reader, writer = await asyncio.open_unix_connection(path.parent / "egress.sock")
    try:
        writer.write(core.broker_worker_packet(b"C", path.name, b""))
        await writer.drain()
        counts = core.json_decode(await asyncio.wait_for(reader.read(4096), 5))
        return core.worker_job_services(counts, proxy, service_key)
    finally:
        writer.close()


async def job_allowed(path):
    """True for an active owner, False for a revoked job, None while Studio is offline."""
    writer = None
    try:
        async with asyncio.timeout(3):
            reader, writer = await asyncio.open_unix_connection(path.parent / "egress.sock")
            writer.write(core.broker_worker_packet(b"A", path.name, b""))
            await writer.drain()
            answer = await reader.readexactly(1)
            return answer == b"1"
    except (OSError, EOFError, TimeoutError):
        return None
    finally:
        if writer is not None:
            writer.close()


def output_paths(path):
    output = spool.work(path) / "output"
    root = output.resolve()
    return core.output_files((file, file.relative_to(output).parts) for file in spool.files(output)
                             if file.resolve().is_relative_to(root))


def prepare_sources(path, job):
    if not job.get("sources"):
        return
    root, uid = path.parent, job["owner"]
    entries = library.read(root, uid)
    inputs = spool.work(path) / "inputs"

    def copy(source, target):
        target.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb") as src, target.open("xb") as dest:
            return core.worker_copy_stream(src.read, dest.write, (path / "cancel").exists,
                                           lambda: shutil.disk_usage(target.parent).free, spool.DISK_FLOOR)

    core.worker_copy_sources(job, entries, inputs, root, library, copy)


class Job:
    def __init__(self, path):
        self.path = path
        self.data = spool.work(path)
        self.status = {"state": "running", "progress": 0}
        self.tracker = media_progress.Tracker(path / "run", self.status)
        self.available = spool.LIBRARY_MAX
        self.start = time.monotonic()
        self.last_save = 0
        self.secrets = []
        self.log_bytes = 0
        self.youtube_login = False
        self.download_error = ""

    def save(self):
        try:
            with spool.open_regular(self.path / "run" / ".ffmpeg-command") as stream:
                line = core.worker_command(stream.read(3000), (str(self.path), str(self.data)))
            if line is not None:
                self.status["command"] = line
        except OSError:
            pass
        spool.write(self.path / "status.json", self.status)

    def output(self, line, stream, index, total):
        core.worker_process_line(self, line, stream, index, total, shutil.disk_usage, time.monotonic)

    async def drain(self, reader, stream, index, total):
        output = core.WorkerPipe()
        while block := await reader.read(4096):
            for line in output.push(block):
                self.output(line, stream, index, total)
        if remainder := output.finish():
            self.output(remainder, stream, index, total)

    async def run(self, command, env, stream, index, count):
        sandbox = str(Path(__file__).with_name("media_sandbox.py"))
        process = await asyncio.create_subprocess_exec(
            sys.executable, sandbox, str(self.path), *command, cwd=self.path / "run", env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        reader = asyncio.create_task(self.drain(process.stdout, stream, index, count))
        reason = ""
        schedule = core.WorkerSchedule(self.start, MAX_RUNTIME)
        try:
            while process.returncode is None:
                await asyncio.sleep(0.3)
                if reader.done():
                    reader.result()
                self.tracker.merging(index, count)
                if time.monotonic() - self.last_save >= 0.5:
                    self.save()
                    self.last_save = time.monotonic()
                reason, inspect = schedule.poll(time.monotonic(), (self.path / "cancel").exists())
                if inspect:
                    try:
                        output = await asyncio.to_thread(spool.usage, self.data / "output")
                        working = await asyncio.to_thread(spool.usage, self.data / "home", self.path / "run")
                    except FileNotFoundError:
                        continue
                    # During muxing FFmpeg writes a copy before removing the source streams.
                    limits = MAX_RESULTS, spool.WORK_RESERVE, spool.DISK_FLOOR
                    reason = core.worker_budget(self, output, working, limits, archive_limits,
                                                lambda: shutil.disk_usage(self.data).free)
                if reason:
                    break
        finally:
            if process.returncode is None or reason or (self.path / "cancel").exists():
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)
                # The shell can exit first while its downloader still holds an open tunnel.
                await asyncio.sleep(0.25)
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.wait()
            try:
                await asyncio.wait_for(reader, 3)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
        return process.returncode, "cancelled" if (self.path / "cancel").exists() else reason

    async def process(self):
        try:
            data = spool.read(self.path / "job.json")
            await self._process(data)
        except Exception as error:  # contain a broken job without stopping the worker's other services
            print("Media job failed:", type(error).__name__, flush=True)
            core.worker_failure(self.status, error, spool.SPACE_ERRORS, time.time())
            try:
                spool.write(self.path / "status.json", self.status)
            except OSError as write_error:
                print("Media job status unavailable:", type(write_error).__name__, flush=True)

    async def _process(self, data):
        self.save()
        path = self.path
        broker = None
        reason = ""
        failed = False
        archives = {}
        try:
            kind, needs_service, needs_broker = core.worker_needs(data)
            (self.data / "output").mkdir(mode=0o700)
            home = self.data / "home"
            home.mkdir(mode=0o700)
            proxy = ""
            if needs_broker:
                broker = await proxy_socket(path)
                proxy = "http://127.0.0.1:" + str(broker.sockets[0].getsockname()[1])
            env = core.worker_environment(BASE_ENV, str(home), str(home / "deno"), proxy,
                                          str(spool.storage(path.parent)) if self.data != path else "")
            if kind in {"edit", "download"}:
                entries = await asyncio.to_thread(library.read, path.parent, data["owner"])
                self.available = library.usage(entries)["free"]
                if not self.available:
                    self.status["reason"] = "quota"
                    raise library.Full()
            await asyncio.to_thread(prepare_sources, path, data)
            if kind == "download":
                binary = await asyncio.to_thread(ytdlp_versions.active, "/usr/local/bin/yt-dlp")
                commands, extra = download_plan(path, data["download"], proxy, available=self.available, ytdlp_bin=binary)
                archives = await asyncio.to_thread(download_archives, path, data, entries)
            elif kind.endswith("edit"):
                opts = data["edit"]
                services = await job_services(path, proxy, broker.service_key) if needs_service else {}
                self.secrets = core.worker_secrets(services)
                commands, extra = edit_plan(path, opts, services)
                core.worker_track(self.tracker, opts, lambda: min(spool.files(self.data / "inputs")).name)
            else:
                commands, extra = [["/bin/bash", str(TOOLS / "yt-dlp" / YTDLP), "--doctor"]], {}
            (path / "run").mkdir(mode=0o700, exist_ok=True)
            with (path / "log.txt").open("xb") as stream:
                for index, command in enumerate(commands):
                    self.status["item"] = index
                    if (path / "cancel").exists():
                        reason = "cancelled"
                        break
                    command_env = core.worker_begin(self, env, extra, archives, index)
                    if kind == "download" and data["download"].get("fallback_routes"):
                        self.save()
                    code, reason = await self.run(command, command_env, stream, index, len(commands))
                    attempts = core.DownloadAttempts(data["download"]) if kind == "download" else None
                    while attempts is not None and not (path / "cancel").exists():
                        action = attempts.retry(code, reason, self.youtube_login, self.download_error)
                        if action is None:
                            break
                        updated = None
                        if action == "refresh":
                            updated = await asyncio.to_thread(ytdlp_versions.active, "/usr/local/bin/yt-dlp", refresh=True)
                        retry, binary = core.worker_retry(self, action, command_env, extra, binary, updated,
                                                          str(path / "run" / "cookies.txt"))
                        if not retry:
                            continue
                        if action not in ("refresh", "cookies"):
                            self.save()
                        code, reason = await self.run(command, command_env, stream, index, len(commands))
                    failed, advance = core.worker_progress(self.status, failed, code, reason, kind, index, len(commands))
                    if not advance:
                        break
                    self.save()
        except library.Full:
            reason = "space"
        except (KeyError, FileNotFoundError):
            reason = "missing"
        except OSError as exc:
            reason = "space" if exc.errno in spool.SPACE_ERRORS else "worker"
        except (ValueError, subprocess.SubprocessError):
            failed, reason = True, "worker"
        finally:
            if broker is not None:
                broker.close()
                for task in getattr(broker, "tunnels", ()):
                    task.cancel()
                await broker.wait_closed()
            self.save()
            cleanup(path, self.data)
        reason, keep_parts = core.worker_disposition(reason, self.status, (path / "cancel").exists(), failed,
                                                     data["kind"] == "download")
        outputs = await asyncio.to_thread(output_paths, path)
        if keep_parts and not (path / "purge").exists():
            await asyncio.to_thread(partial_files, self.data / "output", self.data / "partial", path, spool.OUTPUT_MAX)
        # Only yt-dlp's confirmed after_move results survive an interrupted playlist.
        output = self.data / "output"
        relative = ((file, file.relative_to(output).as_posix()) for file in outputs)
        files, downloads, reason, publish = core.worker_publication(self, data, relative, failed, reason, archives)
        if publish:
            try:
                if not await asyncio.to_thread(library.publish, path, data, files, downloads=downloads):
                    files, reason = [], "cancelled"
            except library.Full:
                files, reason = [], "quota"
            except library.Conflict:
                files, reason = [], "conflict"
        if not files:
            shutil.rmtree(self.data / "output", ignore_errors=True)
        spool.write(path / "files.json", files)
        core.finish_media(self.status, self.tracker.rows, files, failed, reason, time.time())
        self.save()


def cleanup(path, data, *, restart=False):
    files, directories = core.worker_cleanup_paths(path, data, restart)
    for file in files:
        file.unlink(missing_ok=True)
    for directory in directories:
        shutil.rmtree(directory, ignore_errors=True)


def reap(root, *, startup=False):
    now = time.time()
    folders = (root / audio_worker.DIRECTORY).glob("job-*")
    for folder in core.worker_expired(folders, now, audio.TIMEOUT_SEC + 60):
        shutil.rmtree(folder, ignore_errors=True)

    def publish(path, job, status, snapshots):
        try:
            names = spool.read(path / "files.json", status.get("files", []))
            library.publish(path, job, names, snapshots=snapshots)
            return True
        except (OSError, library.Conflict):
            return False

    def cancel(path):
        (path / "cookies.txt").unlink(missing_ok=True)
        shutil.rmtree(spool.work(path) / "inputs", ignore_errors=True)

    core.worker_recover(spool.jobs(root), startup, now, spool, publish, cleanup, cancel)


async def main():
    root = spool.root()
    env = environment(root)
    reap(root, startup=True)
    next_reap = time.monotonic() + 10
    task = None
    stop = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    try:
        office = await office_preview.start(root)
    except OSError as error:
        print("Office preview unavailable:", type(error).__name__, flush=True)
        office = None
    sound = await audio_worker.start(root)
    try:
        while not stop.is_set():
            if task and task.done():
                if not task.cancelled() and (error := task.exception()) is not None:
                    print("Media task failed:", type(error).__name__, flush=True)
                task = None
            if task is None:
                if time.monotonic() >= next_reap:
                    reap(root)
                    next_reap = time.monotonic() + 10
                    if env["ready"] and os.getenv("STUDIO_YTDLP_UPDATES") == "1":
                        binary = await asyncio.to_thread(ytdlp_versions.active, "yt-dlp")
                        if binary != env.get("selected_ytdlp"):
                            env["selected_ytdlp"] = binary
                            env["versions"]["yt-dlp"] = await asyncio.to_thread(version, binary, "--version")
                if env["ready"]:
                    try:
                        selected = core.worker_next(spool.jobs(root), spool.status, lambda path: (path / "cancel").exists())
                    except FileNotFoundError:
                        continue
                    if selected is not None:
                        verdict = await job_allowed(selected)
                        if verdict is True and not (selected / "cancel").exists():
                            task = asyncio.create_task(Job(selected).process())
                        elif verdict is False:
                            with contextlib.suppress(FileNotFoundError):
                                (selected / "cancel").touch()
            spool.write(root / "worker.json", {**env, "seen": time.time()})
            await asyncio.sleep(1)
    finally:
        if office is not None:
            office.close()
            await office.wait_closed()
        if sound is not None:
            sound.close()
            await sound.wait_closed()
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
