"""Подготовка, повтор и публикация результатов медиаворкера."""
from .reference_media_control import output_files
from .reference_media_runner import worker_tools
from .reference_spool_files import worker_copy_sources
from .reference_workbench_jobs import media_chat_save
from .reference_worker_control import media_stage_job
from .reference_worker_launch import worker_track_plan, worker_edit_plan
from .reference_worker_schedule import worker_publication


def worker_probe_tools(restricted, version, tools, scripts, render):
    versions = {"ffmpeg": version("ffmpeg", "-version"), "yt-dlp": version("yt-dlp", "--version"),
                "deno": version("deno", "--version"), "vot": version("vot-cli-live", "--version")}
    ready = (tools / "ffmpeg" / scripts[0]).is_file() and (tools / "yt-dlp" / scripts[1]).is_file()
    return worker_tools(restricted, versions, ready, render.exists())


def worker_tracks(path, opts, binary, spool, tools):
    work = spool.work(path)
    inputs = sorted(spool.files(work / "inputs"))
    return worker_track_plan(path / "run", work / "output", inputs, opts, binary, tools)


def worker_edit_setup(path, opts, services, binary, track, tools, adapters):
    if opts and opts.get("operation"):
        return track(path, opts, binary)
    folder, script = tools
    copytree, work = adapters
    run = path / "run"
    copytree(folder / "ffmpeg", run)
    return worker_edit_plan(run, work(path) if opts else None, opts, services, binary, script)


def worker_stage_sources(path, job, spool, library, copy):
    if not job.get("sources"):
        return
    root = path.parent
    entries = library.read(root, job["owner"])
    worker_copy_sources(job, entries, spool.work(path) / "inputs", root, library, copy)


def worker_outputs(path, spool):
    output = spool.work(path) / "output"
    root = output.resolve()
    return output_files((file, file.relative_to(output).parts) for file in spool.files(output)
                        if file.resolve().is_relative_to(root))


def worker_output_records(job, data, outputs, failed, reason, archives):
    output = job.data / "output"
    relative = ((file, file.relative_to(output).as_posix()) for file in outputs)
    return worker_publication(job, data, relative, failed, reason, archives)


def worker_problem(exc, failed, full, space_errors):
    if isinstance(exc, full):
        return failed, "space"
    if isinstance(exc, (KeyError, FileNotFoundError)):
        return failed, "missing"
    if isinstance(exc, OSError):
        return failed, "space" if exc.errno in space_errors else "worker"
    return True, "worker"


def worker_confirm_start(folder, allowed):
    cancel = folder / "cancel"
    if allowed is True:
        return not cancel.exists()
    if allowed is False:
        try:
            cancel.touch()
        except FileNotFoundError:
            pass
    return False


def worker_doctor(tools, script):
    return [["/bin/bash", str(tools / "yt-dlp" / script), "--doctor"]], {}


def worker_process_log(path):
    (path / "run").mkdir(mode=0o700, exist_ok=True)
    return (path / "log.txt").open("xb")


def workbench_manifest(uid, body, headers, now, environment, services, fail):
    proxy, encrypt = services
    job = body.model_dump(mode="json")
    try:
        url = media_stage_job(job, uid, now(), headers.get("x-studio-confirmed") == "1", environment,
                              proxy.personal_sealed, proxy.server)
    except ValueError as exc:
        fail(*exc.args)
        raise
    if url:
        job["proxy_sealed"] = encrypt(url).decode("ascii")
    return job


def workbench_retry_check(folder, original, spool, fail):
    if not original.get("download") or spool.status(folder).get("state") not in spool.INTERRUPTED:
        fail(409, "media_state", "Это задание нельзя продолжить")


def workbench_upload_check(path, staged, status, fail):
    if status(path).get("state") != "uploading" or path in staged:
        fail(409, "media_state", "Файлы этого задания уже приняты или загружаются")


def workbench_results(path, spool, complete, fail):
    state = spool.status(path).get("state")
    if complete:
        if state != "done":
            fail(409, "media_state", "Результат ещё не готов")
    elif state not in {"done", "failed", "cancelled"}:
        fail(409, "media_state", "Задание ещё выполняется")
    return spool.read(path / "files.json", [])


def workbench_destination(uid, body, raw, access, files, preview, transcribe):
    chat, project = access
    if body.kind == "chat":
        chat(uid, body.id)
    else:
        project(uid, body.id, write=True)
    name = files._source_name(raw)
    kind = preview.preview_kind(name)
    mime = transcribe(name) or (kind if kind in preview.PREVIEW_MEDIA.values() else "application/octet-stream")
    return name, mime


def workbench_deliver(db, uid, body, saved, access, files, creation):
    chat, project, fail = access
    mid, name, mime = saved
    if body.kind == "project":
        project(uid, body.id, write=True)
        name = files._available_name(body.id, None, name)
        return files._insert(uid, body.id, None, name, mid) | {"name": name, "media_id": mid}
    chat(uid, body.id)
    item = media_chat_save(db, uid, body.id, mid, (name, mime), *creation)
    if item is None:
        fail(404, "not_found", "Файл не найден")
    return item
