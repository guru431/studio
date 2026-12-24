"""Run the pinned video tools in the Studio media container, which has no external network interface."""
import asyncio
import hmac
import secrets
import configparser
import contextlib
import json
import os
import posixpath
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath

import media_spool as spool
import media_library as library
import media_progress
import audio
import audio_worker
import office_preview
import ytdlp_versions
from media_broker import exchange
from media_sandbox import restrict, supported

TOOLS = Path(os.environ.get("STUDIO_MEDIA_TOOLS", "/opt/studio/video-tools"))
YTDLP = "Downloading_from_YouTube_v21.sh"
FFMPEG = "FFmpeg_Converter_run_v21.sh"
MAX_RUNTIME = 4 * 3600
MAX_RESULTS = 12000
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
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


def download_plan(path, opts, proxy, *, available=spool.LIBRARY_MAX, ytdlp_bin="/usr/local/bin/yt-dlp"):
    quality = opts["quality"]
    subtitle_only = quality.startswith("subs_")
    run_dir = path / "run"
    run_dir.mkdir(mode=0o700)
    if opts.get("metadata_only"):
        helper = run_dir / "metadata.py"
        shutil.copyfile(Path(__file__).with_name("media_metadata.py"), helper)
        (run_dir / "source.url").write_text(opts["urls"][0], encoding="utf-8")
        dest = spool.work(path) / "output" / "info.json"
        return [[sys.executable, "-I", "-B", str(helper), ytdlp_bin, proxy, str(dest)]], {}
    if opts["cookies"] or opts.get("saved_cookies"):
        shutil.copyfile(path / "cookies.txt", run_dir / "cookies.txt")
    runner = run_dir / YTDLP
    shutil.copyfile(TOOLS / "yt-dlp" / YTDLP, runner)
    command = ["/bin/bash", str(runner), "--config", str(path / "config.ini")]
    if subtitle_only:
        command.append("--subs")
    fractional = any("." in (opts[k] or "") for k in ("trim_start", "trim_end"))
    ini(path / "config.ini", {
        "proxy": {"url": proxy},
        "output": {"base_dir": spool.work(path) / "output",
                   "template": "%(uploader,channel|Video)s/%(upload_date)s - %(title).100U.%(ext)s",
                   "playlist_template": "%(uploader,channel|Video)s/%(playlist,playlist_title|Playlist)s/"
                                        "%(playlist_index)03d - %(title).100U.%(ext)s"},
        "network": {"speed_profile": "careful"},
        "download": {"default_quality": "1080" if subtitle_only else quality,
                     "format_preset": opts["format_preset"], "audio_format": "best" if opts["audio_format"] == "wav" else opts["audio_format"],
                     "sponsorblock": opts["sponsorblock"], "use_archive": "false"},
        "subtitles": {"lang": "en" if quality == "subs_en" else "ru", "download_with_video": opts["subtitles"]},
        "cookies": {"method": "file" if opts["cookies"] else "none", "file": run_dir / "cookies.txt"},
        "translation": {"enabled": str(opts["translate"] and not subtitle_only).lower(),
                        "target_lang": opts["target_lang"], "voice_style": opts["voice"],
                        "mode": opts["translation_mode"]},
        "trim": {"start": "+" + opts["trim_start"].replace("-", ":") if opts["trim_start"] and not fractional else "-00:00:00",
                 "end": "+" + opts["trim_end"].replace("-", ":") if opts["trim_end"] and not fractional else "-00:01:00",
                 "force_keyframes": str(opts["exact"]).lower()},
    })
    flags = ["--ignore-config", "--proxy", proxy, "--http-chunk-size", "8M",
             "--max-filesize", str(available), *media_progress.arguments(run_dir)]
    flags.append("--continue")
    if opts.get("recorded_only"):
        query = "!is_live & duration <= 600"
        if opts.get("trim_end"):
            from media_options import _seconds
            if _seconds(opts["trim_end"]) - _seconds(opts["trim_start"] or "00-00-00") <= 600:
                query = "!is_live"
        flags += ["--match-filter", query, "--no-playlist"]
    if opts["format_preset"] == "auto" and not subtitle_only:
        flags.append("--check-formats")
    if opts.get("playlist_items"):
        flags += ["--playlist-items", opts["playlist_items"]]
    if opts["playlist_start"] is not None:
        flags += ["--playlist-start", str(opts["playlist_start"])]
    if opts["playlist_end"] is not None:
        flags += ["--playlist-end", str(opts["playlist_end"])]
    # Explicit quality and fractional cuts override the shell preset's yt-dlp arguments.
    override = []
    if opts.get("max_height") and quality != "audio" and not subtitle_only:
        height = opts["max_height"]
        override += ["-f", f"bv*[height<={height}]+ba/b[height<={height}]"]
    if quality == "audio" and opts["audio_format"] == "wav":
        override += ["-x", "--audio-format", "wav"]
    if opts.get("full_playlist"):
        override.append("--yes-playlist")
    if fractional:
        start = (opts["trim_start"] or "00-00-00").replace("-", ":")
        end = (opts["trim_end"] or "inf").replace("-", ":")
        override += ["--download-sections", f"*{start}-{end}"]
    launcher = path / "yt-dlp"
    launcher.write_text('#!/bin/sh\nif [ -n "$STUDIO_DOWNLOAD_ARCHIVE" ]; then\n'
                        '    set -- --download-archive "$STUDIO_DOWNLOAD_ARCHIVE" "$@"\nfi\n'
                        'if [ -n "$STUDIO_YOUTUBE_LOGIN" ]; then\n'
                        '    set -- --cookies "$STUDIO_YOUTUBE_LOGIN" "$@"\nfi\n'
                        'exec "${STUDIO_VERIFIED_YTDLP:-' + ytdlp_bin + '}" ' + shlex.join(flags) +
                        ' "$@" ' + shlex.join(override) + '\n', encoding="utf-8")
    launcher.chmod(0o700)
    extra = {"YTDLP_BIN": str(launcher)}
    if opts["translate"] and not subtitle_only:
        # The pinned shell runner sets this variable to 0 for VOT. Enforce certificate checks in the child.
        verified = run_dir / "vot-verified"
        verified.write_text('#!/bin/sh\nexport NODE_TLS_REJECT_UNAUTHORIZED=1\nexec /usr/local/bin/vot-cli-live "$@"\n',
                            encoding="utf-8", newline="\n")
        verified.chmod(0o700)
        extra["VOT_BIN"] = str(verified)
    return [command + [url] for url in opts["urls"]], extra


def _profile(job):
    return {k: v for k, v in (job.get("download") or {}).items() if k not in {
        "reuse", "fallback_routes", "proxy", "cookies", "saved_cookies"}}


def partial_files(source, dest, control, limit):
    """Retain only resumable pieces until the original job expires, never as library entries."""
    for file in spool.files(source):
        if not file.name.endswith((".part", ".ytdl")):
            continue
        target = dest / spool.relative_name(file.relative_to(source).as_posix())
        if target.exists():
            continue
        try:
            with spool.open_regular(file) as src:
                size = os.fstat(src.fileno()).st_size
                if size > limit or shutil.disk_usage(dest.parent).free < size + spool.DISK_FLOOR:
                    continue
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with target.open("xb") as out:
                    while chunk := src.read(1 << 20):
                        if (control / "purge").exists():
                            raise OSError()
                        out.write(chunk)
                limit -= size
        except OSError:
            target.unlink(missing_ok=True)


def download_archives(path, job, entries):
    contents = {}
    completed = list(job.get("completed", []))
    previous = job.get("previous")
    reuse = (job.get("download") or {}).get("reuse")
    if previous or reuse:
        for folder in spool.jobs(path.parent):
            if folder == path or (folder / "purge").exists() or (not reuse and folder.name != previous):
                continue
            original = spool.read(folder / "job.json", {})
            if original.get("owner") != job["owner"] or _profile(original) != _profile(job):
                continue
            if reuse and spool.status(folder).get("state") in {"failed", "cancelled", "done"}:
                completed.extend(spool.read(folder / "downloaded.json", []))
            if folder.name == previous:
                partial_files(spool.work(folder) / "partial", spool.work(path) / "output", path, spool.OUTPUT_MAX)
    for index, archive, asset in completed:
        if asset in entries and library.file_path(path.parent, job["owner"], asset).is_file():
            contents.setdefault(index, set()).add(archive)
    archives = {}
    for index, records in contents.items():
        archive = path / "run" / f"archive-{index}.txt"
        archive.write_text("\n".join(sorted(records)) + "\n", encoding="utf-8")
        archives[index] = str(archive)
    return archives


def yes(value):
    return "yes" if value else "no"


def optional(value):
    return "-" if value is None else "+" + str(value)


def archive_limits():
    def limit(key, ceiling):
        value = os.getenv(key, "")
        return int(value) if value.isascii() and value.isdigit() and len(value) <= 11 and 0 < int(value) <= ceiling else ceiling
    return limit("STUDIO_ARCHIVE_FILES", 20000), limit("STUDIO_ARCHIVE_BYTES", 20 << 30)


def track_plan(path, opts, ffmpeg):
    run = path / "run"
    path = spool.work(path)
    inputs = sorted(spool.files(path / "inputs"))
    mode = opts["operation"]
    pair = mode in {"mix", "replace", "add", "mux_subs", "burn_subs"}
    if mode == "join":
        if not 2 <= len(inputs) <= 50:
            raise ValueError("input count")
    elif len(inputs) != (2 if pair else 1):
        raise ValueError("input count")
    video = ["-protocol_whitelist", "file,pipe", "-i", str(inputs[0])]
    if mode == "unpack":
        run.mkdir(exist_ok=True, mode=0o700)
        helper = run / "unpack.py"
        shutil.copyfile(Path(__file__).with_name("media_unpack.py"), helper)
        count, budget = archive_limits()
        return [[sys.executable, "-I", "-B", str(helper), str(inputs[0]), str(path / "output"),
                 str(count), str(budget), str(spool.DISK_FLOOR)]], {}
    if mode == "probe":
        return [["/usr/bin/ffprobe", "-v", "error", *video, "-show_entries",
                 "format=format_name,duration,size,bit_rate:stream=codec_name,codec_type,width,height,sample_rate,channels,"
                 "avg_frame_rate,r_frame_rate,bit_rate:stream_tags=language",
                 "-of", "json", "-o", str(path / "output" / "info.json")]], {}
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-nostats", "-progress", "pipe:1", "-y"]
    output = path / "output"
    if mode == "join":
        run.mkdir(exist_ok=True, mode=0o700)
        commands, playlist = [], []
        for i, source in enumerate(inputs):
            segment = run / f"normalized{i}.mkv"
            part = run / f"part{i}.mkv"
            # Always provide stereo audio, including for silent or shorter clips.
            commands.append([*cmd, "-protocol_whitelist", "file,pipe", "-i", str(source),
                             "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-map", "0:V:0", "-map", "0:a:0?",
                             "-map", "1:a", "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,"
                             "pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p",
                             "-af", "aresample=48000,apad", "-ac", "2", "-shortest", "-c:v", "libx264",
                             "-preset", "veryfast", "-c:a", "aac", str(segment)])
            commands.append([*cmd, "-protocol_whitelist", "file,pipe", "-i", str(segment),
                             "-map", "0:v:0", "-map", "0:a:0", "-c", "copy", str(part)])
            playlist.append("file " + part.name)
        manifest = run / "inputs.ffconcat"
        manifest.write_text("\n".join(playlist) + "\n", encoding="ascii", newline="\n")
        commands.append([*cmd, "-protocol_whitelist", "file,pipe", "-f", "concat", "-safe", "1",
                         "-i", str(manifest), "-c", "copy", str(output / "joined.mp4")])
        return commands, {}
    if mode == "frame_png":
        return [[*cmd, "-ss", str(opts.get("frame_time", 0)), *video, "-map", "0:V:0", "-frames:v", "1",
                 "-update", "1", str(output / "frame.png")]], {}
    if mode in ("mux_subs", "burn_subs"):
        ext = inputs[1].suffix.lower()
        if ext not in (".srt", ".vtt", ".ass") or inputs[1].stat().st_size > 16 << 20:
            raise ValueError("subtitle format")
        if mode == "mux_subs":
            return [[*cmd, *video, "-protocol_whitelist", "file,pipe", "-i", str(inputs[1]),
                     "-map", "0:V:0", "-map", "0:a?", "-map", "1:s:0", "-c", "copy",
                     "-c:s", "ass" if ext == ".ass" else "srt", "-metadata:s:s:0",
                     "language=" + (opts.get("track_language") or "und"), str(output / "subtitles.mkv")]], {}
        run.mkdir(exist_ok=True, mode=0o700)
        sub = "captions" + ext
        shutil.copyfile(inputs[1], run / sub)
        return [[*cmd, *video, "-vf", "subtitles=" + sub, "-c:v", "libx264", "-c:a", "aac",
                 str(output / "subtitles.mp4")]], {}
    if mode == "cut":
        from media_options import cut_ranges
        segments = cut_ranges(opts["ranges"])
        run.mkdir(exist_ok=True, mode=0o700)
        commands, playlist = [], []
        exact = opts.get("accurate", True)
        codecs = ["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac"] if exact else ["-c", "copy"]
        result = path / "output" / ("clips.mp4" if exact else "clips.mkv")
        for i, (start, end) in enumerate(segments):
            part = run / f"clip{i}.mkv"
            target = result if len(segments) == 1 else part
            limit = [] if end is None else ["-t", f"{(end-start)/1000:.3f}"]
            commands.append([*cmd, "-ss", f"{start/1000:.3f}", *video, *limit, "-map", "0:V:0?", "-map", "0:a:0?",
                             *codecs, str(target)])
            playlist.append("file " + part.name)
        if len(segments) > 1:
            manifest = run / "clips.ffconcat"
            manifest.write_text("\n".join(playlist) + "\n", encoding="ascii", newline="\n")
            commands.append([*cmd, "-protocol_whitelist", "file,pipe", "-f", "concat", "-safe", "1",
                             "-i", str(manifest), "-c", "copy", str(result)])
        return commands, {}
    if opts.get("start"):
        cmd += ["-ss", opts["start"].replace("-", ":")]
    cmd += video
    if mode in {"gif", "webm", "wav_16k_mono"}:
        if opts.get("length"):
            cmd += ["-t", opts["length"].replace("-", ":")]
        if mode == "gif":
            cmd += ["-vf", "fps=12,scale='min(720,iw)':-2:flags=lanczos", "-an", "-loop", "0", str(output / "loop.gif")]
        elif mode == "webm":
            cmd += ["-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-c:a", "libopus", str(output / "video.webm")]
        else:
            cmd += ["-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(output / "speech.wav")]
        return [cmd], {}
    if mode == "clip":
        cmd += ["-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "veryfast"]
    else:
        cmd += ["-protocol_whitelist", "file,pipe", "-i", str(inputs[1]), "-map", "0:v:0", "-c:v", "copy"]
        effect = f"atempo={opts.get('track_speed', 1)}"
        if mode == "mix":
            volume = opts.get("original_volume", 0.3)
            cmd += ["-filter_complex", f"[1:a:0]{effect}[dub];[0:a:0][dub]amix=inputs=2:duration=first:weights={volume} 1[out]",
                    "-map", "[out]"]
        else:
            if mode == "add":
                cmd += ["-map", "0:a:0?"]
            cmd += ["-filter_complex", f"[1:a:0]{effect},apad[dub]", "-map", "[dub]", "-shortest"]
        if opts.get("track_language"):
            cmd += ["-metadata:s:a:1" if mode == "add" else "-metadata:s:a:0", "language=" + opts["track_language"]]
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
                      shlex.quote(str(run_dir / ".ffmpeg-command")) + '; fi\n'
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
            "folders": {"source": spool.work(path) / "inputs", "destination": spool.work(path) / "output"},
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
                      "enable_log": yes(opts["enable_log"]), "log_file": spool.work(path) / "output" / "ffmpeg_convert.log"},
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
    clients = set()
    service_key = secrets.token_urlsafe(32)

    async def accept(reader, writer):
        task = asyncio.current_task()
        clients.add(task)
        other = None
        try:
            header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
            lines = header.split(b"\r\n")
            request_line = lines[0].split()
            service = len(request_line) == 3 and request_line[1].startswith(b"/studio-")
            if service:
                auth = [line.partition(b":")[2].strip() for line in lines[1:] if line.partition(b":")[0].lower() == b"authorization"]
                if len(auth) != 1 or not hmac.compare_digest(auth[0], b"Bearer " + service_key.encode("ascii")):
                    return
            remote, other = await asyncio.open_unix_connection(path.parent / "egress.sock")
            other.write((b"S" if service else b"P") + path.name.encode("ascii") + header)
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
        writer.write(b"C" + path.name.encode("ascii"))
        await writer.drain()
        counts = json.loads(await asyncio.wait_for(reader.read(4096), 5))
        services = {}
        for kind in ("asr", "remote"):
            count = counts.get(kind, 0)
            if type(count) is not int or not 0 <= count <= 100:
                raise ValueError("service count")
            if count:
                suffix = "/v1" if kind == "remote" else ""
                services[kind] = " ".join(f"{proxy}/studio-{kind}/{n}{suffix}" for n in range(count))
                services[kind + "_key"] = service_key
        return services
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
    output = spool.work(path) / "output"
    root = output.resolve()
    return sorted((file for file in spool.files(output)
                   if file.resolve().is_relative_to(root) and not any(
                       part.startswith(".") for part in file.relative_to(output).parts)
                   and not file.name.endswith((".part", ".ytdl", ".tmp", ".part-frag"))), key=str)


def prepare_sources(path, job):
    ids = job.get("sources")
    if not ids:
        return
    root, uid = path.parent, job["owner"]
    edit = job.get("edit") or {}
    tracks = edit.get("operation") in {"mix", "replace", "add", "mux_subs", "burn_subs"}
    entries = library.read(root, uid)
    names = [PurePosixPath(library.entry(entries, key)["path"]) for key in ids]
    if any(name.is_absolute() or ".." in name.parts or "\\" in str(name) for name in names):
        raise ValueError("Invalid library path")
    common = PurePosixPath(posixpath.commonpath([name.parent.as_posix() for name in names]))
    inputs = spool.work(path) / "inputs"
    for i, (key, name) in enumerate(zip(ids, names)):
        source = library.file_path(root, uid, key)
        target = inputs / (f"{1 if job.get('library_audio') else i}-{name.name}" if tracks else name.relative_to(common))
        if edit.get("operation") == "join":
            index = edit["library_positions"][i] if edit.get("library_positions") else i
            target = inputs / f"{index:02}-{name.name}"
        if not target.resolve().is_relative_to(inputs.resolve()):
            raise ValueError("Invalid editor input path")
        target.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb") as src, target.open("xb") as dest:
            while chunk := src.read(4 << 20):
                if (path / "cancel").exists():
                    return
                if shutil.disk_usage(target.parent).free < spool.DISK_FLOOR + len(chunk):
                    raise library.Full()
                dest.write(chunk)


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
                line = stream.read(3000).decode("utf-8", "replace").strip()
            if line:
                self.status["command"] = line.replace(str(self.path) + "/", "").replace(str(self.data) + "/", "")
        except OSError:
            pass
        spool.write(self.path / "status.json", self.status)

    def output(self, line, stream, index, total):
        line = ANSI.sub("", line.decode("utf-8", "replace"))
        try:
            event = self.tracker.accept(line, index, total)
        except (ValueError, TypeError):
            event = False  # Truncated or incomplete progress output must not abort the download.
        line = line.replace(str(self.path) + "/", "").replace(str(self.data) + "/", "")
        for secret in self.secrets:
            line = line.replace(secret, "***")
        line = line[:3000]
        if "larger than max-filesize" in line:
            self.status["reason"] = "quota"
        if not event and media_progress.YOUTUBE_LOGIN.match(line):
            self.youtube_login = True
        if not event and ("HTTP Error 403" in line or "HTTP Error 429" in line):
            self.download_error = "blocked"
        if not event and ytdlp_versions.extraction_error(line):
            self.download_error = "extractor"
        if not event and ("No space left on device" in line or "Disk quota exceeded" in line):
            self.status.update(reason="space", disk_free=shutil.disk_usage(self.data).free)
        if not event and self.log_bytes < 1024 * 1024:
            data = (line + "\n").encode("utf-8")
            if self.log_bytes + len(data) > 1024 * 1024:
                data = data[:1024 * 1024 - self.log_bytes].decode("utf-8", "ignore").encode("utf-8")
            self.log_bytes += stream.write(data)
            stream.flush()
        if not event and ("Команда: " in line or "[DRY-RUN]" in line):
            self.status["command"] = line.split("Команда: ", 1)[-1]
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
            sys.executable, sandbox, str(self.path), *command, cwd=self.path / "run", env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        reader = asyncio.create_task(self.drain(process.stdout, stream, index, count))
        reason = ""
        next_check = 0
        try:
            while process.returncode is None:
                await asyncio.sleep(0.3)
                if reader.done():
                    reader.result()
                self.tracker.merging(index, count)
                if time.monotonic() - self.last_save >= 0.5:
                    self.save()
                    self.last_save = time.monotonic()
                if (self.path / "cancel").exists():
                    reason = "cancelled"
                elif time.monotonic() - self.start >= MAX_RUNTIME:
                    reason = "timeout"
                elif time.monotonic() >= next_check:
                    next_check = time.monotonic() + 1
                    try:
                        files, size = await asyncio.to_thread(spool.usage, self.data / "output")
                        work_files, work_size = await asyncio.to_thread(spool.usage, self.data / "home", self.path / "run")
                    except FileNotFoundError:
                        continue
                    # During muxing FFmpeg writes a copy before removing the source streams.
                    max_files = archive_limits()[0] + 1 if self.tracker.track and self.tracker.track.get("operation") == "unpack" else MAX_RESULTS
                    if files + work_files > max_files or work_size > spool.WORK_RESERVE:
                        reason = "size"
                    elif size > 2 * self.available:
                        reason = "quota"
                    elif (free := shutil.disk_usage(self.data).free) < spool.DISK_FLOOR:
                        self.status["disk_free"] = free
                        reason = "space"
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
            space = isinstance(error, OSError) and error.errno in spool.SPACE_ERRORS
            self.status.update(state="failed", finished=time.time(), reason="space" if space else "worker")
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
            kind = data["kind"]
            options = data.get("edit") or {}
            needs_service = kind.endswith("edit") and (options.get("asr") or options.get("remote"))
            (self.data / "output").mkdir(mode=0o700)
            home = self.data / "home"
            home.mkdir(mode=0o700)
            env = {**BASE_ENV, "HOME": str(home), "TMPDIR": str(home), "DENO_DIR": str(home / "deno")}
            if kind == "download" or needs_service:
                broker = await proxy_socket(path)
                proxy = "http://127.0.0.1:" + str(broker.sockets[0].getsockname()[1])
                env.update(http_proxy=proxy, https_proxy=proxy, HTTP_PROXY=proxy, HTTPS_PROXY=proxy, ALL_PROXY=proxy,
                           NODE_USE_ENV_PROXY="1", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
            if self.data != path:
                env["STUDIO_MEDIA_DATA"] = str(spool.storage(path.parent))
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
                self.secrets = [value for key, value in services.items() if key.endswith("_key") and value]
                commands, extra = edit_plan(path, opts, services)
                if opts and opts.get("operation"):
                    self.tracker.begin(min(spool.files(self.data / "inputs")).name)
                    if opts["operation"] != "probe":
                        self.tracker.track = opts
            else:
                commands, extra = [["/bin/bash", str(TOOLS / "yt-dlp" / YTDLP), "--doctor"]], {}
            (path / "run").mkdir(mode=0o700, exist_ok=True)
            with (path / "log.txt").open("xb") as stream:
                for index, command in enumerate(commands):
                    self.status["item"] = index
                    if (path / "cancel").exists():
                        reason = "cancelled"
                        break
                    command_env = {**env, **extra}
                    if index in archives:
                        command_env["STUDIO_DOWNLOAD_ARCHIVE"] = archives[index]
                    self.youtube_login = False
                    self.download_error = ""
                    self.status.pop("route", None)
                    if kind == "download" and data["download"].get("fallback_routes"):
                        self.save()
                    code, reason = await self.run(command, command_env, stream, index, len(commands))
                    if (kind == "download" and code and not reason and self.download_error == "extractor"
                            and not (path / "cancel").exists()):
                        updated = await asyncio.to_thread(ytdlp_versions.active, "/usr/local/bin/yt-dlp", refresh=True)
                        if updated != binary:
                            self.download_error = ""
                            binary = updated
                            extra["STUDIO_VERIFIED_YTDLP"] = command_env["STUDIO_VERIFIED_YTDLP"] = updated
                            code, reason = await self.run(command, command_env, stream, index, len(commands))
                    if (kind == "download" and self.youtube_login and not reason and data["download"].get("saved_cookies")
                            and not (path / "cancel").exists()):
                        command_env["STUDIO_YOUTUBE_LOGIN"] = str(path / "run" / "cookies.txt")
                        code, reason = await self.run(command, command_env, stream, index, len(commands))
                    if (kind == "download" and data["download"].get("fallback_routes") and code and not reason
                            and not (path / "cancel").exists() and self.download_error != "extractor"):
                        primary = data["download"]["proxy"]
                        for mode in ("configured", "direct"):
                            if mode == primary:
                                continue
                            self.status["route"] = mode
                            self.save()
                            code, reason = await self.run(command, command_env, stream, index, len(commands))
                            if not code or reason or (path / "cancel").exists():
                                break
                    failed |= code != 0
                    if reason or (failed and kind == "edit"):
                        break
                    self.status["progress"] = round((index + 1) * 100 / len(commands), 1)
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
            for name in ("cookies.txt", "config.ini", "yt-dlp", ".ffmpeg-command", ".merge-progress"):
                (path / name).unlink(missing_ok=True)
            for directory in (self.data / "inputs", path / "run", self.data / "home"):
                shutil.rmtree(directory, ignore_errors=True)
        if (path / "cancel").exists():
            reason = "cancelled"
        elif self.status.get("reason") in {"quota", "space"}:
            reason = self.status["reason"]
        outputs = await asyncio.to_thread(output_paths, path)
        if reason or failed:
            if data["kind"] == "download" and reason not in ("space", "quota") and not (path / "purge").exists():
                await asyncio.to_thread(partial_files, self.data / "output", self.data / "partial", path, spool.OUTPUT_MAX)
            # Only yt-dlp's confirmed after_move results survive an interrupted playlist.
            outputs = [file for file in outputs if file in self.tracker.finished]
        files = [file.relative_to(self.data / "output").as_posix() for file in outputs]
        if not files and data["kind"] == "download" and not reason and (failed or not archives):
            if self.youtube_login:
                reason = "youtube_login"
            else:
                reason = self.download_error or ("network" if "retry" in self.status else "empty")
        if files and not (data.get("edit") or {}).get("dry_run"):
            downloads = {name: archive for name, file in zip(files, outputs)
                         if (archive := self.tracker.finished.get(file)) is not None}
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
        terminal = "cancelled" if reason == "cancelled" else "failed" if failed or reason else "done"
        self.status.pop("retry", None)
        if terminal == "done":
            for item in self.tracker.rows:
                for key in item.keys() - {"name"}:
                    item[key] = 100
            self.status.update(progress=100, file_progress=100)
        self.status.update(state=terminal, finished=time.time(), reason=reason, file_count=len(files), archive=len(files) > 1,
                           files=files[:100])
        self.save()


def reap(root, *, startup=False):
    now = time.time()
    for folder in (root / audio_worker.DIRECTORY).glob("job-*"):
        try:
            if now - folder.stat().st_mtime > audio.TIMEOUT_SEC + 60:
                shutil.rmtree(folder, ignore_errors=True)
        except FileNotFoundError:
            pass
    snapshots = {}
    jobs = spool.jobs(root)
    if startup:
        jobs = sorted(jobs, key=lambda p: spool.status(p).get("published", 0))
    for path in jobs:
        status = spool.status(path)
        file = path / "status.json"
        try:
            stamp = file.stat().st_mtime if file.exists() else path.stat().st_mtime
        except FileNotFoundError:
            continue
        if (status.get("state") == "done" and (path / "output").is_dir()
                and not (path / "purge").exists()):
            job = spool.read(path / "job.json", {})
            if not (job.get("edit") or {}).get("dry_run") and "owner" in job:
                try:
                    names = spool.read(path / "files.json", status.get("files", []))
                    library.publish(path, job, names, snapshots=snapshots)
                except (OSError, library.Conflict):
                    continue  # Keep the original result intact until it can be imported.
        if (path / "purge").exists():
            spool.remove_job(path)
        elif startup and status.get("state") == "running":
            for name in ("cookies.txt", "config.ini", ".ffmpeg-command", "yt-dlp"):
                (path / name).unlink(missing_ok=True)
            for directory in (spool.work(path) / "inputs", path / "run", spool.work(path) / "home", spool.work(path) / "output"):
                shutil.rmtree(directory, ignore_errors=True)
            spool.write(file, {"state": "failed", "reason": "restart"})
        elif now - stamp > spool.TTL:
            spool.remove_job(path)
        elif (path / "cancel").exists() and status.get("state") in {"queued", "uploading", "cancelled"} and now - stamp > 10:
            (path / "cookies.txt").unlink(missing_ok=True)
            shutil.rmtree(spool.work(path) / "inputs", ignore_errors=True)
            if status["state"] != "cancelled":
                spool.write(file, {"state": "cancelled"})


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
                    queued = [path for path in spool.jobs(root) if spool.status(path).get("state") == "queued"
                              and not (path / "cancel").exists()]
                    if queued:
                        try:
                            selected = min(queued, key=lambda path: (path / "status.json").stat().st_mtime)
                        except FileNotFoundError:
                            continue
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
