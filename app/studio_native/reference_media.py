"""Команды обработки медиа, прогресс и выбор файлов. Эталон разработки без сборки Rust."""
import json
from pathlib import Path, PurePosixPath
import re


def cut_ranges(spec):
    """Return pairs of millisecond positions in the user's order."""
    def position(text):
        if not re.fullmatch(r"(?:[0-9]{1,3}:)?[0-9]{1,3}:[0-5][0-9](?:\.[0-9]{1,3})?|[0-9]{1,7}(?:\.[0-9]{1,3})?", text):
            raise ValueError("time")
        base, _, fraction = text.partition(".")
        parts = list(map(int, base.split(":")))
        if len(parts) == 3 and parts[1] > 59:
            raise ValueError("minutes")
        return sum(n * 60**i for i, n in enumerate(reversed(parts))) * 1000 + int(fraction.ljust(3, "0"))

    intervals = []
    for pair in spec.split(";"):
        start, sep, end = pair.strip().replace("–", "-").partition("-")
        a = position(start.strip())
        b = position(end.strip()) if end.strip() else None
        if not sep or (b is not None and b <= a) or len(intervals) >= 50:
            raise ValueError("cut")
        intervals.append((a, b))
    return intervals


def probe_seconds(out):
    times = [line.split("=", 1)[1] for line in out.decode("ascii", "replace").splitlines()
             if line.startswith("out_time_us=")]
    try:
        return int(times[-1]) / 1e6
    except (IndexError, ValueError):
        return None


# A filename or MIME type is not a format check. Allow self-contained media inputs only.
INPUT = ["-protocol_whitelist", "file", "-format_whitelist",
         "aac,ac3,aiff,amr,ape,asf,avi,caf,dts,eac3,flac,flv,matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,"
         "mp3,mpeg,mpegts,ogg,rm,wav,wv,w64", "-i"]
COMPRESS = ["-vn", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "32k"]
WAV = ["-vn", "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le"]


def validate_dub(options, count):
    if set(options) != {"cues", "duration", "mix", "volume"}:
        raise ValueError()
    cues, duration, volume = options["cues"], options["duration"], options["volume"]
    if (type(duration) is not int or not 1 <= duration <= 600000 or options["mix"] not in ("mix", "add", "replace")
            or type(volume) not in (int, float) or not 0 <= volume <= 1
            or not isinstance(cues, list) or not 1 <= len(cues) == count-2 <= 80):
        raise ValueError()
    for a, b, speed in cues:
        if (type(a) is not int or type(b) is not int or not 0 <= a < b <= duration+60000
                or type(speed) not in (int, float) or not 1 <= speed <= 8):
            raise ValueError()


def voiceover(binary, sources, destination, options):
    BASE = [binary, "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    validate_dub(options, len(sources))
    cues = options["cues"]
    end = max(options["duration"], max(c[1] for c in cues))/1000
    caption = sources[1]
    if any(c in caption for c in "'\n\r,;[]"):
        raise ValueError("caption")
    caption = caption.replace("\\", "\\\\").replace(":", r"\:")
    cmd = [*BASE, *INPUT, str(sources[0])]
    filters, tracks, active = [], [], []
    for i, (start, stop, speed) in enumerate(cues, 1):
        cmd.extend([*INPUT, str(sources[i+1])])
        filters.append(f"[{i}:a:0]aresample=24000,atempo={speed},atrim=duration={(stop-start)/1000},"
                       f"asetpts=PTS-STARTPTS,adelay={start}:all=1[cue{i}]")
        tracks.append(f"[cue{i}]")
        active.append(f"between(t,{start/1000},{stop/1000})")
    filters.append("".join(tracks) + f"amix=inputs={len(tracks)}:normalize=0,apad=whole_dur={end}[read]")
    mix = options["mix"]
    if mix == "mix":
        filters.extend([f"[0:a:0]volume={options['volume']}:enable='{'+'.join(active)}'[bed]",
                        "[bed][read]amix=inputs=2:duration=longest:normalize=0,alimiter[out]"])
    video = ("scale='min(iw,1920)':'min(ih,1080)':force_original_aspect_ratio=decrease:force_divisible_by=2,"
             f"tpad=stop_mode=clone:stop_duration={end},subtitles=filename='{caption}'")
    return [*cmd, "-filter_complex", ";".join(filters), "-map", "0:V:0", "-vf", video,
            *(["-map", "0:a:0"] if mix == "add" else []), "-map", "[out]" if mix == "mix" else "[read]",
            "-metadata:s:a:" + ("1" if mix == "add" else "0"), "language=rus", "-metadata", "comment=Synthetic voice",
            "-t", str(end), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-c:a", "aac",
            "-movflags", "+faststart", str(destination)]


def audio_plan(binary, operation, sources, destination, timing, speech, listing):
    BASE = [binary, "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    start, length = timing
    speed, codec = speech
    if operation == "original_voice":
        return [*BASE, *INPUT, sources[0], "-map", "0:a:0", *COMPRESS, destination], None
    if operation == "vot_voice":
        return [*BASE, *INPUT, sources[0], "-map", "0:a:m:language:rus", *WAV, "-t", "605", destination], None
    if operation == "video_check":
        return [*BASE, *INPUT, sources[0], "-map", "0:V:0", "-map", "0:a:0", "-t", "0.5",
                             "-f", "null", "-"], None
    if operation == "probe":
        return [*BASE, *INPUT, sources[0], "-vn", "-f", "null", "-progress", "pipe:1", "-nostats", "-"], None
    if operation == "last_frame":
        return [*BASE, "-sseof", "-1", *INPUT, sources[0], "-map", "0:V:0", "-an",
                             "-fps_mode", "passthrough", "-update", "1", destination], None
    if operation in ("concat", "concat_video"):
        if any("\n" in str(p) or "\r" in str(p) for p in sources):
            raise ValueError("audio options")
        text = "".join("file '{}'\n".format(str(p).replace("'", "'\\''")) for p in sources)
        formats = "concat,mp3" if operation == "concat" else "concat,mov,mp4,m4a,3gp,3g2,mj2"
        return [*BASE, "-protocol_whitelist", "file", "-format_whitelist", formats,
                             "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(destination)], text
    argv = [*BASE]
    if start is not None:
        argv += ["-ss", f"{start:.3f}"]
    if operation == "cut":
        argv += ["-t", f"{length:.3f}"]
    for source in sources:
        argv += [*INPUT, str(source)]
    if operation.startswith("speech-"):
        suffix = operation.removeprefix("speech-")
        argv += ["-vn", "-af", f"atempo={speed}", "-c:a", codec]
        if suffix == "pcm":
            argv += ["-f", "s16le", "-ac", "1", "-ar", "24000"]
    elif operation == "join":
        joined = "".join(f"[{i}:a]" for i in range(len(sources))) + f"concat=n={len(sources)}:v=0:a=1[a]"
        argv += ["-filter_complex", joined, "-map", "[a]", "-ac", "1", "-c:a", "libmp3lame", "-q:a", "4"]
    elif operation == "wav":
        argv += [*WAV, "-t", f"{length:.3f}"]
    elif operation == "cut":
        # Исходник уже CBR MP3. Второе кодирование добавляет задержку ещё одного кодировщика.
        argv += ["-vn", "-c:a", "copy"]
    else:
        argv += COMPRESS
    return [*argv, str(destination)], None


START = "studio:begin "
STEP = "studio:step "
DONE = "studio:done "
PERCENT = re.compile(r"^\s*\[(download|[#. -]+)\]\s*(\d{1,3}(?:\.\d+)?)\s*%\s*(.*)")
RETRY = re.compile(r"Retrying\s*\((\d+)/(\d+)\)", re.I)
DURATION = re.compile(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)")


def seconds(clock):
    hours, minutes, seconds = map(int, clock.split("-"))
    return hours * 3600 + minutes * 60 + seconds


def track_duration(line, start, length):
    if match := DURATION.search(line):
        duration = int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])
        if start:
            duration -= seconds(start)
        if length:
            duration = min(duration, seconds(length))
        return duration


def track_percent(line, duration):
    if duration > 0 and (match := re.fullmatch(r"out_time_us=(\d+)", line)):
        return min(99.9, round(int(match[1]) / (duration * 10000), 1))


def merge_percent(data, duration):
    if duration > 0:
        for line in reversed(data.splitlines()[-40:]):
            if match := re.fullmatch(rb"out_time_us=(\d+)\s*", line):
                return min(99.9, round(int(match[1]) / (duration * 10000), 1))


def download_event(line):
    if line.startswith(START):
        duration, audio, title = line[len(START):].split(" ", 2)
        return "begin", str(json.loads(title)), audio != "-", float(duration)
    if line.startswith(STEP):
        video, _, state, value = line[len(STEP):].split(maxsplit=3)
        percent = None
        if state == "finished":
            percent = 100
        elif match := re.search(r"(\d+(?:\.\d+)?)%", value):
            percent = min(99.9, float(match[1]))
        return "step", "audio" if video == "none" else "video", percent
    if line.startswith(DONE):
        filename, *identity = map(json.loads, line[len(DONE):].split("\t"))
        archive = None
        if len(identity) == 2:
            extractor, video = identity
            if (isinstance(extractor, str) and re.fullmatch(r"[\w.-]{1,100}", extractor)
                    and isinstance(video, str) and 0 < len(video) <= 1000 and video == video.strip()
                    and not any(ord(char) < 32 for char in video)):
                archive = f"{extractor.lower()} {video}"
        return "done", filename, archive
    if retry := RETRY.search(line):
        return "retry", int(retry[1]), int(retry[2])
    if match := PERCENT.match(line):
        name = "" if match[1] == "download" else match[3].split("  · ")[0]
        return "file", name, float(match[2])


def track_commands(ffmpeg, inputs, run, output, opts, ext):
    run, output = Path(run), Path(output)
    mode = opts["operation"]
    manifest_data = None
    video = ["-protocol_whitelist", "file,pipe", "-i", str(inputs[0])]
    if mode == "probe":
        probe = Path(ffmpeg).with_name("ffprobe.exe" if str(ffmpeg).lower().endswith(".exe") else "ffprobe")
        return [[str(probe), "-v", "error", *video, "-show_entries",
                 "format=format_name,duration,size,bit_rate:stream=codec_name,codec_type,width,height,sample_rate,channels,"
                 "avg_frame_rate,r_frame_rate,bit_rate:stream_tags=language",
                 "-of", "json", "-o", str(output / "info.json")]], None
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-nostats", "-progress", "pipe:1", "-y"]
    if mode == "join":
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
        manifest_data = manifest.name, "\n".join(playlist) + "\n"
        commands.append([*cmd, "-protocol_whitelist", "file,pipe", "-f", "concat", "-safe", "1",
                         "-i", str(manifest), "-c", "copy", str(output / "joined.mp4")])
        return commands, manifest_data
    if mode == "frame_png":
        return [[*cmd, "-ss", str(opts.get("frame_time", 0)), *video, "-map", "0:V:0", "-frames:v", "1",
                 "-update", "1", str(output / "frame.png")]], None
    if mode in ("mux_subs", "burn_subs"):
        if mode == "mux_subs":
            return [[*cmd, *video, "-protocol_whitelist", "file,pipe", "-i", str(inputs[1]),
                     "-map", "0:V:0", "-map", "0:a?", "-map", "1:s:0", "-c", "copy",
                     "-c:s", "ass" if ext == ".ass" else "srt", "-metadata:s:s:0",
                     "language=" + (opts.get("track_language") or "und"), str(output / "subtitles.mkv")]], None
        sub = "captions" + ext
        return [[*cmd, *video, "-vf", "subtitles=" + sub, "-c:v", "libx264", "-c:a", "aac",
                 str(output / "subtitles.mp4")]], None
    if mode == "cut":
        segments = cut_ranges(opts["ranges"])
        commands, playlist = [], []
        exact = opts.get("accurate", True)
        codecs = ["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac"] if exact else ["-c", "copy"]
        result = output / ("clips.mp4" if exact else "clips.mkv")
        for i, (start, end) in enumerate(segments):
            part = run / f"clip{i}.mkv"
            target = result if len(segments) == 1 else part
            limit = [] if end is None else ["-t", f"{(end-start)/1000:.3f}"]
            commands.append([*cmd, "-ss", f"{start/1000:.3f}", *video, *limit, "-map", "0:V:0?", "-map", "0:a:0?",
                             *codecs, str(target)])
            playlist.append("file " + part.name)
        if len(segments) > 1:
            manifest = run / "clips.ffconcat"
            manifest_data = manifest.name, "\n".join(playlist) + "\n"
            commands.append([*cmd, "-protocol_whitelist", "file,pipe", "-f", "concat", "-safe", "1",
                             "-i", str(manifest), "-c", "copy", str(result)])
        return commands, manifest_data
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
        return [cmd], None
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
    cmd += ["-c:a", "aac", str(output / "video.mp4")]
    return [cmd], None


def library_usage(entries, limit):
    sizes = [item["size"] for item in entries.values() if item["size"] is not None]
    used = sum(sizes)
    return {"count": len(sizes), "size": used, "limit": limit,
            "free": max(0, limit - used)}


def library_sources(entries, ids):
    """Expand folders in path order, retaining the order of explicitly selected files."""
    files = {}
    for key in ids:
        item = entries[key]
        if item["size"] is not None:
            files[key] = item
            continue
        prefix = item["path"] + "/"
        nested = sorted(((ident, row) for ident, row in entries.items()
                         if row["size"] is not None and row["path"].startswith(prefix)),
                        key=lambda pair: pair[1]["path"])
        files.update(nested)
    return files


def library_children(entries, prefix, limit):
    folders = []
    items = {}
    for key, item in entries.items():
        name = item["path"]
        if item["size"] is None:
            folders.append({"id": key, "path": name})
        if name.startswith(prefix) and "/" not in name[len(prefix):]:
            items[name[len(prefix):]] = {"id": key, "name": name[len(prefix):], **item,
                                         "modified": item.get("modified", item["created"]),
                                         "bytes": item["size"] or 0, "files": 0, "folders": 0}
    for item in entries.values():
        name = item["path"]
        if not name.startswith(prefix):
            continue
        top, sep, _ = name[len(prefix):].partition("/")
        if sep:
            row = items[top]
            row["folders" if item["size"] is None else "files"] += 1
            row["bytes"] += item["size"] or 0
            row["modified"] = max(row["modified"], item["created"], item.get("modified", 0))
    return {**library_usage(entries, limit), "path": prefix.rstrip("/"), "items": list(items.values()), "folders": folders}


def library_selected(entries, ids):
    """Only siblings can be selected together. Include descendants once for ZIP and delete."""
    if len(set(ids)) != len(ids) or len({entries[key]["path"].rpartition("/")[0] for key in ids}) != 1:
        raise ValueError("selection")
    paths = {entries[key]["path"] for key in ids}
    return {key: item for key, item in entries.items()
            if item["path"] in paths or any(str(p) in paths for p in PurePosixPath(item["path"]).parents)}


def _seconds(value):
    hours, minutes, seconds = map(float, value.split("-"))
    return hours * 3600 + minutes * 60 + seconds


def download_ranges(playlist_items, playlist_start, playlist_end, trim_start, trim_end):
    if playlist_items:
        if playlist_start or playlist_end:
            raise ValueError("playlist")
        for part in playlist_items.split(","):
            if not re.fullmatch(r"[1-9][0-9]{0,5}(?:-[1-9][0-9]{0,5})?", part):
                raise ValueError("playlist")
            bounds = list(map(int, part.split("-")))
            if not bounds[0] <= bounds[-1] <= 100000:
                raise ValueError("playlist")
    if playlist_end is not None and playlist_end < (playlist_start or 1):
        raise ValueError("playlist")
    if trim_end and _seconds(trim_end) <= _seconds(trim_start or "00-00-00"):
        raise ValueError("trim")


def progress_args(merge):
    return ["--no-simulate", "--progress", "--newline", "--no-color",
            "--print", "before_dl:" + START + "%(duration|0)s %(requested_formats.1.format_id|-)s %(title)j",
            "--progress-template", "download:" + STEP + "%(info.vcodec|-)s %(info.acodec|-)s "
            "%(progress.status)s %(progress._percent_str)s",
            "--print", "after_move:" + DONE + "%(filepath)j\t%(extractor_key|)j\t%(id|)j", "--no-quiet",
            "--postprocessor-args", 'Merger+ffmpeg_o:-progress "' + merge + '"']


def download_config(opts, proxy, available, output, cookies, merge):
    quality = opts["quality"]
    subtitle_only = quality.startswith("subs_")
    fractional = any("." in (opts[k] or "") for k in ("trim_start", "trim_end"))
    config = {
        "proxy": {"url": proxy},
        "output": {"base_dir": output,
                   "template": "%(uploader,channel|Video)s/%(upload_date)s - %(title).100U.%(ext)s",
                   "playlist_template": "%(uploader,channel|Video)s/%(playlist,playlist_title|Playlist)s/"
                                        "%(playlist_index)03d - %(title).100U.%(ext)s"},
        "network": {"speed_profile": "careful"},
        "download": {"default_quality": "1080" if subtitle_only else quality,
                     "format_preset": opts["format_preset"], "audio_format": "best" if opts["audio_format"] == "wav" else opts["audio_format"],
                     "sponsorblock": opts["sponsorblock"], "use_archive": "false"},
        "subtitles": {"lang": "en" if quality == "subs_en" else "ru", "download_with_video": opts["subtitles"]},
        "cookies": {"method": "file" if opts["cookies"] else "none", "file": cookies},
        "translation": {"enabled": str(opts["translate"] and not subtitle_only).lower(),
                        "target_lang": opts["target_lang"], "voice_style": opts["voice"],
                        "mode": opts["translation_mode"]},
        "trim": {"start": "+" + opts["trim_start"].replace("-", ":") if opts["trim_start"] and not fractional else "-00:00:00",
                 "end": "+" + opts["trim_end"].replace("-", ":") if opts["trim_end"] and not fractional else "-00:01:00",
                 "force_keyframes": str(opts["exact"]).lower()},
    }
    flags = ["--ignore-config", "--proxy", proxy, "--http-chunk-size", "8M",
             "--max-filesize", str(available), *progress_args(merge)]
    flags.append("--continue")
    if opts.get("recorded_only"):
        query = "!is_live & duration <= 600"
        if opts.get("trim_end"):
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
    return config, flags, override, subtitle_only, opts["translate"] and not subtitle_only


def yes(value):
    return "yes" if value else "no"


def optional(value):
    return "-" if value is None else "+" + str(value)


def edit_config(opts, inputs, output, log):
    audio = {key: optional(opts[name]) for key, name in (
        ("codec", "audio_codec"), ("channels", "audio_channels"), ("bitrate", "audio_bitrate"),
        ("sampling_rate", "sampling_rate"), ("normalize", "normalize"))}
    video = {key: optional(opts[name]) for key, name in (
        ("codec", "video_codec"), ("resolution", "resolution"), ("bitrate", "video_bitrate"),
        ("framerate", "framerate"), ("rotation", "rotation"), ("subtitles", "subtitles"),
        ("quality", "quality"), ("container", "container"))}
    video["keep_aspect_ratio"] = "+" + yes(opts["keep_aspect_ratio"])
    config = {
        "folders": {"source": inputs, "destination": output},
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
                  "enable_log": yes(opts["enable_log"]), "log_file": log},
        "remote": {"enabled": yes(opts["remote"] and not opts["asr"]), "endpoint": "${TRANSCODE_URL}",
                   "api_key": "${TRANSCODE_API_KEY}", "prefer": opts["remote_prefer"],
                   "wait_timeout": opts["remote_wait"]},
        "asr": {"enabled": yes(opts["asr"]), "endpoint": "${ASR_URL}", "api_key": "${ASR_API_KEY}",
                "pinned_pubkey": "${ASR_PIN}", "language": opts["asr_lang"], "diarize": yes(opts["diarize"]),
                "num_speakers": opts["speakers"] or ""},
    }
    return config


class TransferProgress:
    def __init__(self, status):
        self.status = status
        self.rows = status.setdefault("transfers", [])
        self.current = None
        self.duration = 0

    def begin(self, name, split=False, duration=0):
        self.current = {"name": name[:240], **({"audio": 0, "video": 0, "merge": 0} if split else {"file": 0})}
        self.rows.append(self.current)
        self.duration = duration
        self.status.pop("retry", None)

    def update(self, phase, percent, index, total):
        self.current[phase] = min(100, max(0, percent))
        values = [n for key, n in self.current.items() if key != "name"]
        value = sum(values) / len(values)
        self.status["file_progress"] = round(value, 1)
        self.status["progress"] = round((index * 100 + value) / total, 1)
        self.status.pop("retry", None)

    def accept(self, line, index, total, track):
        if track is not None:
            if not self.duration:
                self.duration = track_duration(line, track.get("start"), track.get("length")) or 0
            if (value := track_percent(line, self.duration)) is not None:
                self.update("file", value, index, total)
                return True, False, None
        event = download_event(line)
        if event is None:
            return False, False, None
        if event[0] == "begin":
            _, title, split, duration = event
            self.begin(title, split, duration)
            self.update("video" if split else "file", 0, index, total)
            return True, True, None
        if event[0] == "step":
            _, phase, value = event
            if not self.current:
                self.begin("")
            if value is not None:
                self.update("file" if "file" in self.current else phase, value, index, total)
            return True, False, None
        if event[0] == "done":
            _, filename, archive = event
            if self.current:
                for key in self.current.keys() - {"name"}:
                    self.update(key, 100, index, total)
                self.current = None
            return True, False, (filename, archive)
        if event[0] == "retry":
            self.status["retry"] = list(event[1:])
        else:
            _, name, value = event
            if not self.current or (name and self.current["name"] != name):
                self.begin(name)
            if "file" in self.current:
                self.update("file", value, index, total)
        return False, False, None

    def merging(self, data, index, total):
        if (value := merge_percent(data, self.duration)) is not None:
            self.update("merge", value, index, total)
