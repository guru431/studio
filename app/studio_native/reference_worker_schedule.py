"""Поток журнала, проверки заданий и повторная загрузка медиаворкера."""
from .reference_inputs import download_records
from .reference_media_completion import finished_outputs
from .reference_media_control import download_failure
from .reference_worker import worker_lines


class WorkerPipe:
    def __init__(self):
        self._tail = b""

    def push(self, data):
        lines, self._tail = worker_lines(self._tail + data)
        return lines

    def finish(self):
        line, self._tail = self._tail, b""
        return line


class WorkerSchedule:
    def __init__(self, start, lifetime):
        self._start = start
        self._lifetime = lifetime
        self._next = 0

    def poll(self, now, cancelled):
        if cancelled:
            return "cancelled", False
        if now - self._start >= self._lifetime:
            return "timeout", False
        if now >= self._next:
            self._next = now + 1
            return "", True
        return "", False


def worker_download_records(completed, entries, exists):
    return download_records((index, archive) for index, archive, asset in completed if asset in entries and exists(asset))


def worker_retry(job, action, env, extra, binary, updated, cookie_file):
    if action == "refresh":
        if updated == binary:
            return False, binary
        job.download_error = ""
        binary = updated
        extra["STUDIO_VERIFIED_YTDLP"] = env["STUDIO_VERIFIED_YTDLP"] = updated
    elif action == "cookies":
        env["STUDIO_YOUTUBE_LOGIN"] = cookie_file
    else:
        job.status["route"] = action
    return True, binary


def worker_progress(status, failed, code, reason, kind, index, count):
    failed |= code != 0
    if reason or (failed and kind == "edit"):
        return failed, False
    status["progress"] = round((index + 1) * 100 / count, 1)
    return failed, True


def worker_publication(job, data, outputs, failed, reason, archives):
    files, downloads = finished_outputs(outputs, job.tracker.finished, bool(reason or failed))
    if not files and data["kind"] == "download" and not reason and (failed or not archives):
        reason = download_failure(job.youtube_login, job.download_error, job.status)
    publish = bool(files and not (data.get("edit") or {}).get("dry_run"))
    return files, downloads, reason, publish


def worker_cleanup_paths(path, data, restart):
    names = ["cookies.txt", "config.ini", "yt-dlp", ".ffmpeg-command"]
    folders = [data / "inputs", path / "run", data / "home"]
    if restart:
        folders.append(data / "output")
    else:
        names.append(".merge-progress")
    return [path / name for name in names], folders


def worker_candidate(items):
    return min(items, key=lambda item: item[1], default=(None,))[0]


def worker_launcher(program, script, args):
    return [[program, "-I", "-B", str(script), *(str(arg) for arg in args)]], {}


def worker_edit(runner, doctor, env):
    command = ["/bin/bash", str(runner)]
    return [command + ["--doctor"] if doctor else command], env


def worker_usage(sizes):
    count = size = 0
    for value in sizes:
        count += 1
        size += value
    return count, size
