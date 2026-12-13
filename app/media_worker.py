"""Run the pinned video tools in the Studio media container, which has no external network interface."""
import asyncio
import configparser
import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import hashlib
from pathlib import Path

import media_spool as spool
import audio_worker
import office_preview
from media_broker import exchange
from media_sandbox import restrict, supported

TOOLS = Path(os.environ.get("STUDIO_MEDIA_TOOLS", "/opt/studio/video-tools"))
YTDLP = "Downloading_from_YouTube_v21.sh"
FFMPEG = "FFmpeg_Converter_run_v21.sh"
MAX_RUNTIME = 4 * 3600
MAX_RESULTS = 12000
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
PERCENT = re.compile(r"^\s*\[(?:download|[# -]+)\]\s*(\d{1,3}(?:\.\d+)?)\s*%")
BASE_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}


def version(tool, *args):
    try:
        return subprocess.check_output([tool, *args], env=BASE_ENV, timeout=4, stderr=subprocess.DEVNULL
                                       ).decode("utf-8", "replace").splitlines()[0][:160]
    except (OSError, IndexError, subprocess.SubprocessError):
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
    gpu = ["intel"] if Path("/dev/dri/renderD128").exists() else []
    return {"ready": not outcome and bool(versions["ffmpeg"] and versions["yt-dlp"] and
                                          (TOOLS / "ffmpeg" / FFMPEG).is_file() and
                                          (TOOLS / "yt-dlp" / YTDLP).is_file()),
            "versions": versions, "gpu": gpu}


def ini(path, sections):
    config = configparser.ConfigParser(interpolation=None)
    config.read_dict(sections)
    with path.open("w", encoding="utf-8") as stream:
        config.write(stream)


def download_plan(path, opts, proxy, *, ytdlp_bin="/usr/local/bin/yt-dlp"):
    quality = opts["quality"]
    subtitle_only = quality.startswith("subs_")
    run_dir = path / "run"
    run_dir.mkdir(mode=0o700)
    runner = run_dir / YTDLP
    shutil.copyfile(TOOLS / "yt-dlp" / YTDLP, runner)
    command = ["/bin/bash", str(runner), "--config", str(path / "config.ini")]
    if subtitle_only:
        command.append("--subs")
    ini(path / "config.ini", {
        "proxy": {"url": proxy},
        "output": {"base_dir": path / "output"},
        "download": {"default_quality": "1080" if subtitle_only else quality,
                     "format_preset": opts["format_preset"], "audio_format": opts["audio_format"],
                     "sponsorblock": opts["sponsorblock"], "use_archive": "false"},
        "subtitles": {"lang": "en" if quality == "subs_en" else "ru", "download_with_video": opts["subtitles"]},
        "cookies": {"method": "file" if opts["cookies"] else "none", "file": path / "cookies.txt"},
        "translation": {"enabled": str(opts["translate"] and not subtitle_only).lower(),
                        "target_lang": opts["target_lang"], "voice_style": opts["voice"],
                        "mode": opts["translation_mode"]},
        "trim": {"start": "+" + opts["trim_start"].replace("-", ":") if opts["trim_start"] else "-00:00:00",
                 "end": "+" + opts["trim_end"].replace("-", ":") if opts["trim_end"] else "-00:01:00",
                 "force_keyframes": str(opts["exact"]).lower()},
    })
    flags = ["--ignore-config", "--no-color", "--newline", "--proxy", proxy, "--socket-timeout", "20",
             "--max-filesize", str(spool.OUTPUT_MAX)]
    if opts["playlist_start"] is not None:
        flags += ["--playlist-start", str(opts["playlist_start"])]
    if opts["playlist_end"] is not None:
        flags += ["--playlist-end", str(opts["playlist_end"])]
    launcher = path / "yt-dlp"
    launcher.write_text("#!/bin/sh\nexec " + shlex.join([ytdlp_bin, *flags]) + ' "$@"\n', encoding="utf-8")
    launcher.chmod(0o700)
    return [command + [url] for url in opts["urls"]], {"YTDLP_BIN": str(launcher)}


def yes(value):
    return "yes" if value else "no"


def optional(value):
    return "-" if value is None else "+" + str(value)


def track_plan(path, opts, ffmpeg):
    inputs = sorted(spool.files(path / "inputs"))
    mode = opts["operation"]
    if len(inputs) != (1 if mode in {"probe", "clip"} else 2):
        raise ValueError("input count")
    video = ["-protocol_whitelist", "file,pipe", "-i", str(inputs[0])]
    if mode == "probe":
        return [["/usr/bin/ffprobe", "-v", "error", *video, "-show_entries",
                 "format=format_name,duration,size,bit_rate:stream=codec_name,codec_type,width,height,sample_rate,channels",
                 "-of", "json", "-o", str(path / "output" / "info.json")]], {}
    cmd = [ffmpeg, "-nostdin", "-v", "error", "-y"]
    if opts.get("start"):
        cmd += ["-ss", opts["start"].replace("-", ":")]
    cmd += video
    if mode == "clip":
        cmd += ["-map", "0:v:0", "-map", "0:a:0", "-c:v", "libx264", "-preset", "veryfast"]
    else:
        cmd += ["-protocol_whitelist", "file,pipe", "-i", str(inputs[1]), "-map", "0:v:0", "-c:v", "copy"]
        effect = f"atempo={opts.get('track_speed', 1)}"
        if mode == "mix":
            cmd += ["-filter_complex", f"[1:a:0]{effect}[dub];[0:a:0][dub]amix=inputs=2:duration=first:weights=0.3 1[out]",
                    "-map", "[out]"]
        else:
            if mode == "add":
                cmd += ["-map", "0:a:0"]
            cmd += ["-map", "1:a:0", "-filter:a:" + str(int(mode == "add")), effect]
    if opts.get("length"):
        cmd += ["-t", opts["length"].replace("-", ":")]
    cmd += ["-c:a", "aac", str(path / "output" / "video.mp4")]
    return [cmd], {}


def edit_plan(path, opts, services, *, ffmpeg_bin="/usr/bin/ffmpeg"):
    if opts and opts.get("operation"):
        return track_plan(path, opts, ffmpeg_bin)
    run_dir = path / "run"
    shutil.copytree(TOOLS / "ffmpeg", run_dir)
    ffmpeg = run_dir / "ffmpeg"
    ffmpeg.write_text('#!/bin/bash\nargs=()\nrecord=false\nfor arg in "$@"; do\n'
                      '  if [[ "$arg" == -i ]]; then args+=(-protocol_whitelist file,pipe); fi\n'
                      '  if [[ "$arg" == -progress || "$arg" == -y ]]; then record=true; fi\n'
                      '  args+=("$arg")\ndone\n' +
                      'if $record; then printf "%q " ffmpeg "${args[@]}" > ' +
                      shlex.quote(str(path / ".ffmpeg-command")) + '; fi\n'
                      'exec ' + shlex.quote(ffmpeg_bin) + ' "${args[@]}"\n', encoding="utf-8")
    ffmpeg.chmod(0o700)
    env = {}
    if opts:
        audio = {key: optional(opts[name]) for key, name in (
            ("codec", "audio_codec"), ("channels", "audio_channels"), ("bitrate", "audio_bitrate"),
            ("sampling_rate", "sampling_rate"), ("normalize", "normalize"))}
        video = {key: optional(opts[name]) for key, name in (
            ("codec", "video_codec"), ("resolution", "resolution"), ("bitrate", "video_bitrate"),
            ("framerate", "framerate"), ("rotation", "rotation"), ("subtitles", "subtitles"),
            ("quality", "quality"), ("container", "container"))}
        video["keep_aspect_ratio"] = "+" + yes(opts["keep_aspect_ratio"])
        config = {
            "folders": {"source": path / "inputs", "destination": path / "output"},
            "options": {field: yes(opts[field]) for field in ("audio_only", "merge_files", "create_frame",
                         "copy_codecs", "extract_audio_copy", "overwrite_existing")},
            "audio": audio, "video": video,
            "performance": {"threads": "+" + str(opts["threads"] or 4), "parallel_files": "-2"},
            "gpu": {"hw_accel": "+" + opts["hw_accel"], "preset": optional(opts["gpu_preset"]),
                    "tune": optional(opts["gpu_tune"]), "rc": optional(opts["gpu_rc"])},
            "speed": {"playback_speed": optional(opts["speed"])},
            "split": {"start": optional(opts["start"]), "length": optional(opts["length"]),
                      "split_by_silence": yes(opts["split_by_silence"]), "silence_duration": opts["silence_duration"],
                      "silence_threshold": opts["silence_threshold"]},
            "other": {"save_old_extension": yes(opts["save_old_extension"]), "format_files_in": opts["format_files_in"],
                      "subtitles_style": opts["subtitles_style"], "dry_run": yes(opts["dry_run"]),
                      "enable_log": yes(opts["enable_log"]), "log_file": path / "output" / "ffmpeg_convert.log"},
            "remote": {"enabled": yes(opts["remote"] and not opts["asr"]), "endpoint": "${TRANSCODE_URL}",
                       "api_key": "${TRANSCODE_API_KEY}", "prefer": opts["remote_prefer"],
                       "wait_timeout": opts["remote_wait"]},
            "asr": {"enabled": yes(opts["asr"]), "endpoint": "${ASR_URL}", "api_key": "${ASR_API_KEY}",
                    "pinned_pubkey": "${ASR_PIN}", "language": opts["asr_lang"], "diarize": yes(opts["diarize"]),
                    "num_speakers": opts["speakers"] or ""},
        }
        ini(run_dir / "config.ini", config)
        env = {key: services[field] for key, field in (
            ("TRANSCODE_URL", "remote"), ("TRANSCODE_API_KEY", "remote_key"), ("ASR_URL", "asr"),
            ("ASR_API_KEY", "asr_key"), ("ASR_PIN", "asr_pin")) if services.get(field)}
    command = ["/bin/bash", str(run_dir / FFMPEG)]
    return [command if opts else command + ["--doctor"]], env


async def proxy_socket(path):
    async def accept(reader, writer):
        other = None
        try:
            remote, other = await asyncio.open_unix_connection(path.parent / "egress.sock")
            other.write(b"P" + path.name.encode("ascii"))
            await other.drain()
            await exchange(reader, writer, remote, other)
        except OSError:
            pass
        finally:
            if other is not None:
                other.close()
            writer.close()

    return await asyncio.start_server(accept, "127.0.0.1", 0)


async def job_services(path):
    reader, writer = await asyncio.open_unix_connection(path.parent / "egress.sock")
    try:
        writer.write(b"C" + path.name.encode("ascii"))
        await writer.drain()
        return json.loads(await asyncio.wait_for(reader.read(), 5))
    finally:
        writer.close()


async def job_allowed(path):
    """True for an active owner, False for a revoked job, None while Studio is offline."""
    writer = None
    try:
        async with asyncio.timeout(3):
            reader, writer = await asyncio.open_unix_connection(path.parent / "egress.sock")
            writer.write(b"A" + path.name.encode("ascii"))
            await writer.drain()
            answer = await reader.readexactly(1)
            return answer == b"1"
    except (OSError, EOFError, TimeoutError):
        return None
    finally:
        if writer is not None:
            writer.close()


def output_paths(path):
    output = path / "output"
    return sorted((file for file in spool.files(output)
                   if file.resolve().is_relative_to(output) and not any(
                       part.startswith(".") for part in file.relative_to(output).parts)
                   and not file.name.endswith((".part", ".ytdl", ".tmp", ".part-frag"))), key=str)


class DiskBudgetExceeded(OSError):
    pass


def seed_output(path, job):
    """Reuse the most recent successful snapshot of the owner's named destination."""
    old = spool.snapshot(path.parent, job, path)
    if old is None:
        return
    pending = spool.OUTPUT_MAX
    for file in spool.files(old / "output"):
        if not file.resolve().is_relative_to(old / "output"):
            continue
        target = path / "output" / file.relative_to(old / "output")
        if file.name.endswith((".part", ".ytdl", ".tmp")):
            continue
        size = file.stat().st_size
        pending -= size
        if pending < 0 or shutil.disk_usage(path).free < spool.DISK_FLOOR + size:
            raise DiskBudgetExceeded()
        target.parent.mkdir(parents=True, exist_ok=True)
        if file.name.startswith(".") and file.suffix == ".ffconv":
            target.write_bytes(file.read_bytes().replace(os.fsencode(old) + b"/", os.fsencode(path) + b"/"))
        else:
            shutil.copyfile(file, target)


def fingerprints(path, outputs):
    result = {}
    for file in outputs:
        with file.open("rb") as stream:
            result[file.relative_to(path / "output").as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


class Job:
    def __init__(self, path):
        self.path = path
        self.status = {"state": "running", "progress": 0}
        self.start = time.monotonic()
        self.last_save = 0
        self.secrets = []
        self.log_bytes = 0

    def save(self):
        command = self.path / ".ffmpeg-command"
        if command.exists():
            with command.open(encoding="utf-8", errors="replace") as stream:
                line = stream.read(3000).strip()
            if line:
                self.status["command"] = line.replace(str(self.path) + "/", "")
        spool.write(self.path / "status.json", self.status)

    def output(self, line, stream, index, total):
        line = ANSI.sub("", line.decode("utf-8", "replace")).replace(str(self.path) + "/", "")
        for secret in self.secrets:
            line = line.replace(secret, "***")
        line = line[:3000]
        if self.log_bytes < 1024 * 1024:
            self.log_bytes += stream.write(line + "\n")
            stream.flush()
        if "Команда: " in line or "[DRY-RUN]" in line:
            self.status["command"] = line.split("Команда: ", 1)[-1]
        if match := PERCENT.search(line):
            percent = min(100, float(match[1]))
            self.status["file_progress"] = percent
            self.status["progress"] = (index * 100 + percent) / total if total > 1 else None
        now = time.monotonic()
        if now - self.last_save >= 0.4:
            self.save()
            self.last_save = now

    async def drain(self, reader, stream, index, total):
        remainder = b""
        while block := await reader.read(4096):
            lines = re.split(rb"[\r\n]+", remainder + block)
            remainder = lines.pop()[-6000:]
            for line in lines:
                if line:
                    self.output(line, stream, index, total)
        if remainder:
            self.output(remainder, stream, index, total)

    async def run(self, command, env, stream, index, count):
        sandbox = str(Path(__file__).with_name("media_sandbox.py"))
        process = await asyncio.create_subprocess_exec(
            sys.executable, sandbox, str(self.path), *command, cwd=self.path, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        reader = asyncio.create_task(self.drain(process.stdout, stream, index, count))
        reason = ""
        next_check = 0
        try:
            while process.returncode is None:
                await asyncio.sleep(0.3)
                if reader.done():
                    reader.result()
                if (self.path / "cancel").exists():
                    reason = "cancelled"
                elif time.monotonic() - self.start >= MAX_RUNTIME:
                    reason = "timeout"
                elif time.monotonic() >= next_check:
                    next_check = time.monotonic() + 1
                    try:
                        files, size = await asyncio.to_thread(
                            spool.usage, self.path / "output", self.path / "home", self.path / "run")
                    except FileNotFoundError:
                        continue
                    if files > MAX_RESULTS or size > spool.OUTPUT_MAX or shutil.disk_usage(self.path).free < spool.DISK_FLOOR:
                        reason = "size"
                if reason:
                    break
        finally:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)
                try:
                    await asyncio.wait_for(process.wait(), 5)
                except TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    await process.wait()
            if not reader.done():
                try:
                    await asyncio.wait_for(reader, 3)
                except TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
        return process.returncode, reason

    async def process(self):
        try:
            data = spool.read(self.path / "job.json")
            await self._process(data)
        except Exception as error:  # contain a broken job without stopping the worker's other services
            print("Media job failed:", type(error).__name__, flush=True)
            self.status.update(state="failed", finished=time.time(), reason="worker")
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
        before = {}
        try:
            broker = await proxy_socket(path)
            proxy = "http://127.0.0.1:" + str(broker.sockets[0].getsockname()[1])
            (path / "output").mkdir(mode=0o700)
            home = path / "home"
            home.mkdir(mode=0o700)
            env = {**BASE_ENV, "HOME": str(home), "TMPDIR": str(home), "http_proxy": proxy, "https_proxy": proxy,
                   "HTTP_PROXY": proxy, "HTTPS_PROXY": proxy, "ALL_PROXY": proxy,
                   "NODE_USE_ENV_PROXY": "1", "DENO_DIR": str(home / "deno")}
            kind = data["kind"]
            await asyncio.to_thread(seed_output, path, data)
            before = await asyncio.to_thread(lambda: fingerprints(path, output_paths(path)))
            if kind == "download":
                commands, extra = download_plan(path, data["download"], proxy)
            elif kind.endswith("edit"):
                opts = data["edit"]
                services = await job_services(path) if opts and (opts["asr"] or opts["remote"]) else {}
                self.secrets = [value for key, value in services.items() if key.endswith("_key") and value]
                commands, extra = edit_plan(path, opts, services)
            else:
                commands, extra = [["/bin/bash", str(TOOLS / "yt-dlp" / YTDLP), "--doctor"]], {}
            with (path / "log.txt").open("w", encoding="utf-8") as stream:
                for index, command in enumerate(commands):
                    if (path / "cancel").exists():
                        reason = "cancelled"
                        break
                    code, reason = await self.run(command, {**env, **extra}, stream, index, len(commands))
                    failed |= code != 0
                    if reason:
                        break
                    self.status["progress"] = (index + 1) * 100 / len(commands)
                    self.save()
        except DiskBudgetExceeded:
            reason = "size"
        except (OSError, ValueError, subprocess.SubprocessError):
            failed, reason = True, "worker"
        finally:
            if broker is not None:
                broker.close()
                await broker.wait_closed()
            self.save()
            for name in ("cookies.txt", "config.ini", "yt-dlp", ".ffmpeg-command"):
                (path / name).unlink(missing_ok=True)
            for name in ("inputs", "run", "home"):
                shutil.rmtree(path / name, ignore_errors=True)
        outputs = await asyncio.to_thread(output_paths, path)
        if reason == "size" or sum(file.stat().st_size for file in outputs) > spool.OUTPUT_MAX:
            shutil.rmtree(path / "output")
            outputs, reason = [], "size"
        files = [file.relative_to(path / "output").as_posix() for file in outputs]
        after = await asyncio.to_thread(fingerprints, path, outputs) if before else {}
        spool.write(path / "changes.json", [
            "new" if name not in before else "inherited" if before[name] == after[name] else "changed"
            for name in files])
        spool.write(path / "files.json", files)
        terminal = "cancelled" if reason == "cancelled" else "failed" if failed or reason else "done"
        if terminal == "done":
            previous = spool.snapshot(path.parent, data, path)
            stamp = spool.status(previous).get("published", 0) if previous else 0
            self.status.update(progress=100, file_progress=100, published=max(time.time_ns(), stamp + 1))
        self.status.update(state=terminal, finished=time.time(), reason=reason, file_count=len(files), archive=len(files) > 1,
                           files=files[:100])
        self.save()


def reap(root, *, startup=False):
    now = time.time()
    for path in spool.jobs(root):
        status = spool.status(path)
        file = path / "status.json"
        stamp = file.stat().st_mtime if file.exists() else path.stat().st_mtime
        if (path / "purge").exists():
            shutil.rmtree(path)
        elif startup and status.get("state") == "running":
            for name in ("cookies.txt", "config.ini", ".ffmpeg-command", "yt-dlp"):
                (path / name).unlink(missing_ok=True)
            for name in ("inputs", "run", "home"):
                shutil.rmtree(path / name, ignore_errors=True)
            spool.write(file, {"state": "failed", "reason": "restart"})
        elif now - stamp > spool.TTL:
            shutil.rmtree(path)
        elif (path / "cancel").exists() and status.get("state") in {"queued", "uploading", "cancelled"} and now - stamp > 10:
            (path / "cookies.txt").unlink(missing_ok=True)
            shutil.rmtree(path / "inputs", ignore_errors=True)
            if status["state"] != "cancelled":
                spool.write(file, {"state": "cancelled"})


async def main():
    root = spool.root()
    env = environment(root)
    reap(root, startup=True)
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
                await task
                task = None
            if task is None:
                reap(root)
                if env["ready"]:
                    queued = [path for path in spool.jobs(root) if spool.status(path).get("state") == "queued"
                              and not (path / "cancel").exists()]
                    if queued:
                        selected = min(queued, key=lambda path: (path / "status.json").stat().st_mtime)
                        verdict = await job_allowed(selected)
                        if verdict is True and not (selected / "cancel").exists():
                            task = asyncio.create_task(Job(selected).process())
                        elif verdict is False and selected.exists():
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
