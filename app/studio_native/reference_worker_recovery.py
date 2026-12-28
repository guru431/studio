"""Восстановление очереди, остановка владельца и подготовка файлов к публикации."""
from .reference_media_retry import worker_cleanup


def worker_expired(folders, now, lifetime):
    result = []
    for folder in folders:
        try:
            if now - folder.stat().st_mtime > lifetime:
                result.append(folder)
        except FileNotFoundError:
            continue
    return result


def worker_recover(folders, startup, now, spool, publish, restart, cancel):
    snapshots = {}
    if startup:
        folders = sorted(folders, key=lambda p: spool.status(p).get("published", 0))
    for path in folders:
        status = spool.status(path)
        file = path / "status.json"
        try:
            stamp = file.stat().st_mtime if file.exists() else path.stat().st_mtime
        except FileNotFoundError:
            continue
        state = status.get("state")
        if state == "done" and (path / "output").is_dir() and not (path / "purge").exists():
            job = spool.read(path / "job.json", {})
            if not (job.get("edit") or {}).get("dry_run") and "owner" in job:
                if not publish(path, job, status, snapshots):
                    continue
        action = worker_cleanup(state, startup, now - stamp, spool.TTL,
                                (path / "purge").exists(), (path / "cancel").exists())
        if action == "purge":
            spool.remove_job(path)
        elif action == "restart":
            restart(path, spool.work(path), restart=True)
            spool.write(file, {"state": "failed", "reason": "restart"})
        elif action == "cancel":
            cancel(path)
            if state != "cancelled":
                spool.write(file, {"state": "cancelled"})


def worker_stop_jobs(folders, uid, purge, spool, broker):
    for folder in folders:
        try:
            if (spool.read(folder / "job.json", {}).get("owner") == uid
                    and (purge or spool.status(folder).get("state") in spool.ACTIVE)):
                (folder / "cancel").touch()
                if broker is not None:
                    broker.cancel(folder.name)
                if purge:
                    (folder / "purge").touch()
        except FileNotFoundError:
            continue


def library_stage(names, output, temp, legacy, copy):
    prepared = {}
    for index, name in enumerate(names):
        source = output / name
        if not source.is_file() or source.is_symlink() or not source.resolve().is_relative_to(output.resolve()):
            if legacy:
                continue
            raise FileNotFoundError()
        target = temp / str(index)
        copy(source, target)
        prepared[index] = (target, source.stat().st_mtime)
    return prepared


def library_measure(prepared):
    return {i: (path.stat().st_size, modified) for i, (path, modified) in prepared.items()}


def worker_archive_files(path, contents):
    archives = {}
    for index, records in contents.items():
        archive = path / "run" / f"archive-{index}.txt"
        archive.write_text(records, encoding="utf-8")
        archives[index] = str(archive)
    return archives
