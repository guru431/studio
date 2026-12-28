"""Публикация результатов и восстановление незаконченной записи индекса медиатеки."""
from .reference_media import library_children
from .reference_media_index import library_publish
from .reference_media_inventory import (
    library_downloaded, library_legacy, library_plan, library_previous, library_unclaimed,
)
from .reference_media_records import library_committed, library_transfers, library_unpublished
from .reference_media_staging import library_prefix
from .reference_worker_recovery import library_measure


def library_start_write(entries, intent, read, remove):
    previous = library_previous(entries)
    for key in library_unclaimed(entries, read(intent, [])):
        remove(key)
    intent.unlink(missing_ok=True)
    return previous


def library_after_write(entries, previous, intent, remove, failed):
    if failed:
        for key in library_unpublished(entries, previous):
            remove(key)
    else:
        try:
            intent.unlink(missing_ok=True)
        except OSError:
            pass
        for key in previous - entries.keys():
            remove(key)


def library_folder(entries, parent, legacy_dir, maximum):
    prefix = library_prefix(entries, parent)
    if legacy_dir:
        for key, item in library_legacy(entries, prefix):
            try:
                item["modified"] = (legacy_dir / key).stat().st_mtime
            except OSError:
                pass
    return library_children(entries, prefix, maximum)


def library_publication_status(path, entries, read):
    if (path / "purge").exists():
        return False
    if library_committed(read(path / "assets.json", []), entries):
        return True
    return None


def library_allocate(entries, names, prepared, destination, history, quota, adapters):
    changes, previous = history
    created, free = quota
    create, full, conflict = adapters
    files = library_plan(names, library_measure(prepared), destination, changes, previous)
    try:
        return library_publish(entries, files, created, free, create)
    except ValueError as exc:
        if str(exc) == "quota":
            raise full() from None
        raise conflict() from None


def library_commit_files(paths, prepared, names, ids, copies, downloads, adapters):
    path, folder, intent = paths
    write, replace = adapters
    links, targets = library_transfers(prepared, folder, ids, copies)
    if downloads:
        write(path / "downloaded.json", library_downloaded(names, ids, downloads))
    write(path / "assets.json", ids)
    write(intent, targets)
    for source, target in links:
        replace(source, target)


def library_clear(entries, folders):
    for base in folders:
        if base.is_dir():
            for key in library_unclaimed(entries, (p.name for p in base.iterdir())):
                (base / key).unlink(missing_ok=True)
    entries.clear()


def media_stage_records(folder, job, phase, spool, cookies):
    spool.prepare(folder)
    if (job.get("download") or {}).get("saved_cookies"):
        saved = cookies(job["owner"])
        if not saved:
            return False
        (folder / "cookies.txt").write_text(saved, encoding="utf-8", newline="\n")
    spool.write(folder / "job.json", job)
    spool.write(folder / "status.json", {"state": phase})
    return True
