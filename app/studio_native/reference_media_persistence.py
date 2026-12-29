"""Запись медиа, хранение файлов пользователя и выдача архива."""
from pathlib import PurePosixPath

from .reference_media_inventory import media_headers
from .reference_media_ledger import media_assign
from .reference_media_records import library_destination, library_item
from .reference_media_staging import library_edit
from .reference_media_stream import media_cleanup_paths, media_delivery_mime, media_parts
from .reference_spool_io import media_discard, media_save_parts
from .reference_stream_digests import stream_zip_sums


def media_commit_record(db, transaction, identity, record, actions):
    mid, uid, rel = identity
    check, now, queue = actions
    entered = False
    try:
        with transaction:
            entered = True
            check(uid)
            media_assign(db, mid, uid, rel, record, now())
    except BaseException:
        if entered:
            queue(uid, [(mid, rel)])
        raise


def media_begin_write(uid, mime, saving, plan, queue):
    row = plan(uid, mime)
    queue(uid, [row])
    saving.add(row[0])
    return row


def media_track_writer(writers, task):
    writers.add(task)
    task.add_done_callback(writers.discard)


def media_release_writer(saving, mid, task):
    if task.done():
        saving.discard(mid)
    else:
        task.add_done_callback(lambda _: saving.discard(mid))


def media_write_record(uid, data, fields, plan, directory, actions, written):
    mime, name, thumb = fields
    allocate, thumbnail, replace, failure = actions
    mid, rel = plan or allocate(uid, mime)
    full = directory / rel
    small = thumbnail(data) if thumb else None
    parts = media_parts(full, mid, data, small)
    try:
        media_save_parts(full.parent, parts, replace)
    except OSError as exc:
        raise failure(uid, exc) from None
    return written(mid, uid, rel, mime, len(data), small is not None, name)


def media_drop_stream(out, paths):
    if out is not None:
        try:
            out.close()
        except OSError:
            pass
    media_discard(paths)


def media_remove_record_files(directory, mid, rel):
    for path in media_cleanup_paths(directory, mid, rel):
        path.unlink(missing_ok=True)


def media_archive_access(uid, rows, require, error, gone):
    if not rows:
        raise error(404, gone)
    require(uid, False, *(row["id"] for row in rows))


def media_archive_live(digest, uid, path, assets, held, checks, error):
    live, protected = checks
    ids = held if path is None else assets[path]
    if not live(digest, uid) or protected(uid, ids):
        raise error("доступ к файлу архива изменился")


def media_seek_archive(file, chunk, sha):
    crc, size, digest = stream_zip_sums(file, chunk, sha)
    file.seek(0)
    return file, crc, size, digest


def media_file_response(row, filename, attachment, download, cache, name):
    return media_delivery_mime(row, name, attachment), media_headers(row, filename, download, cache)


def library_file_path(root, uid, ident, directory, storage):
    local = directory(root, uid) / ident
    return local if local.is_file() else directory(storage(root), uid) / ident


def library_file_asset(root, uid, ident, read, file_path):
    item = library_item(read(root, uid), ident, False)
    target = file_path(root, uid, ident)
    if not target.is_file():
        raise KeyError(ident)
    return target, PurePosixPath(item["path"]).name


def library_prepare_publication(path, job, snapshots, spool, directory):
    uid = job["owner"]
    legacy = snapshots is not None
    changes = spool.read(path / "changes.json", []) if legacy else []
    destination, history = library_destination(job, legacy)
    created = job["created"]
    output = spool.work(path) / "output"
    folder = directory(spool.storage(path.parent), uid)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return uid, legacy, changes, destination, history, created, output, folder


def library_finish_publication(snapshots, history, names, ids, output, remove):
    if snapshots is not None:
        snapshots[history] = dict(zip(names, ids))
    remove(output, ignore_errors=True)
    return True


def library_change_entries(entries, action, ids, parent, name, actions):
    now, create, conflict = actions
    try:
        return library_edit(entries, action, ids, parent, name, now, create)
    except ValueError:
        if action not in ("mkdir", "move", "delete"):
            raise
        raise conflict() from None
