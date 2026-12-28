"""Подготовка команд воркера и выдача хода задания."""
from .reference_media import download_config, edit_config, track_commands
from .reference_media_control import converter_script, download_script, track_inputs, worker_services
from .reference_media_runner import worker_download_commands
from .reference_worker_control import worker_waiting
from .reference_worker_pipeline import worker_ini, worker_line_event
from .reference_worker_schedule import worker_candidate, worker_edit, worker_launcher


def worker_download_plan(path, output, opts, proxy, available, binary, tools):
    script, metadata, program, copy = tools
    run = path / "run"
    run.mkdir(mode=0o700)
    if opts.get("metadata_only"):
        helper = run / "metadata.py"
        copy(metadata, helper)
        (run / "source.url").write_text(opts["urls"][0], encoding="utf-8")
        return worker_launcher(program, helper, (binary, proxy, output / "info.json"))
    if opts["cookies"] or opts.get("saved_cookies"):
        copy(path / "cookies.txt", run / "cookies.txt")
    runner = run / script.name
    copy(script, runner)
    config, flags, override, subtitle_only, translate = download_config(
        opts, proxy, available, str(output), str(run / "cookies.txt"), (run / ".merge-progress").as_posix())
    (path / "config.ini").write_text(worker_ini(config), encoding="utf-8")
    launcher = path / "yt-dlp"
    launcher.write_text(download_script(binary, flags, override), encoding="utf-8")
    launcher.chmod(0o700)
    verified = None
    if translate:
        verified = run / "vot-verified"
        verified.write_text('#!/bin/sh\nexport NODE_TLS_REJECT_UNAUTHORIZED=1\nexec /usr/local/bin/vot-cli-live "$@"\n',
                            encoding="utf-8", newline="\n")
        verified.chmod(0o700)
    return worker_download_commands(opts["urls"], str(runner), str(path / "config.ini"), str(launcher),
                                    subtitle_only, str(verified) if verified else None)


def worker_track_plan(run, output, inputs, opts, ffmpeg, tools):
    module, program, copy, limits, reserve = tools
    mode = opts["operation"]
    ext = track_inputs(mode, len(inputs), inputs[1].suffix if len(inputs) == 2 else "")
    if mode == "unpack":
        run.mkdir(exist_ok=True, mode=0o700)
        helper = run / "unpack.py"
        copy(module, helper)
        count, budget = limits()
        return worker_launcher(program, helper, (inputs[0], output, count, budget, reserve))
    if ext:
        if inputs[1].stat().st_size > 16 << 20:
            raise ValueError("subtitle format")
        if mode == "burn_subs":
            run.mkdir(exist_ok=True, mode=0o700)
            copy(inputs[1], run / ("captions" + ext))
    commands, manifest = track_commands(ffmpeg, [str(p) for p in inputs], str(run), str(output), opts, ext)
    if mode in ("join", "cut"):
        run.mkdir(exist_ok=True, mode=0o700)
    if manifest:
        name, playlist = manifest
        (run / name).write_text(playlist, encoding="ascii", newline="\n")
    return commands, {}


def worker_edit_plan(run, work, opts, services, binary, script):
    ffmpeg = run / "ffmpeg"
    ffmpeg.write_text(converter_script(binary, str(run / ".ffmpeg-command")), encoding="utf-8")
    ffmpeg.chmod(0o700)
    env = {}
    if opts:
        config = edit_config(opts, str(work / "inputs"), str(work / "output"),
                             str(work / "output" / "ffmpeg_convert.log"))
        (run / "config.ini").write_text(worker_ini(config), encoding="utf-8")
        env = worker_services(services)
    return worker_edit(run / script, not opts, env)


def worker_process_line(job, raw, stream, index, total, space_of, monotonic):
    space, data = worker_line_event(job, raw, index, total)
    if space:
        job.status["disk_free"] = space_of(job.data).free
    if data is not None:
        job.log_bytes += stream.write(data)
        stream.flush()
    now = monotonic()
    if now - job.last_save >= 0.4:
        job.save()
        job.last_save = now


def worker_next(folders, status, cancelled):
    queued = worker_waiting(folders, status, cancelled)
    return worker_candidate((path, (path / "status.json").stat().st_mtime) for path in queued)
