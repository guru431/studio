"""Persistent per-account Media folders with a local index and separate content storage.

Only opaque IDs address files on disk. Moving folders changes the index, so a job's
result links and an editor's selection survive a move. Tools never see this directory.
"""
import contextlib
import errno
import os
import shutil
import threading
import tempfile
from weakref import WeakValueDictionary
import time
import uuid
from pathlib import Path, PurePosixPath

import media_spool as spool

LOCK = threading.Lock()
WRITERS = WeakValueDictionary()


class Full(Exception):
    pass


class Conflict(Exception):
    pass


def directory(root, uid):
    return root / "library" / str(int(uid))


def file_path(root, uid, ident):
    # Files published before a data mount was configured remain readable in place.
    local = directory(root, uid) / ident
    return local if local.is_file() else directory(spool.storage(root), uid) / ident


def read(root, uid):
    return spool.read(directory(root, uid) / "index.json", {})


@contextlib.contextmanager
def writing(root, uid):
    folder = directory(root, uid)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with LOCK:
        local = WRITERS.setdefault(uid, threading.Lock())
    with local, (folder / ".lock").open("a") as lock:
        if os.name == "posix":  # Docker web and worker have separate processes.
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        entries = read(root, uid)
        previous = {key for key, row in entries.items() if row["size"] is not None}
        # После аварии файлы могли быть переименованы до атомарной записи index.json.
        intent = folder / ".publishing.json"
        for key in spool.read(intent, []):
            if isinstance(key, str) and spool.IDENT.fullmatch(key) and key not in entries:
                file_path(root, uid, key).unlink(missing_ok=True)
        intent.unlink(missing_ok=True)
        try:
            yield folder, entries
            spool.write(folder / "index.json", entries)
        except BaseException:
            for key, row in entries.items():
                if key not in previous and row["size"] is not None:
                    file_path(root, uid, key).unlink(missing_ok=True)
            raise
        with contextlib.suppress(OSError):
            intent.unlink(missing_ok=True)
        for key in previous - entries.keys():
            file_path(root, uid, key).unlink(missing_ok=True)


def usage(entries):
    sizes = [item["size"] for item in entries.values() if item["size"] is not None]
    used = sum(sizes)
    return {"count": len(sizes), "size": used, "limit": spool.LIBRARY_MAX,
            "free": max(0, spool.LIBRARY_MAX - used)}


def entry(entries, ident, *, folder=False):
    item = entries[ident]
    if folder != (item["size"] is None):
        raise KeyError(ident)
    return item


def asset(root, uid, ident):
    item = entry(read(root, uid), ident)
    target = file_path(root, uid, ident)
    if not target.is_file():
        raise KeyError(ident)
    return target, PurePosixPath(item["path"]).name


def source_files(entries, ids):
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


def children(entries, parent="", *, legacy_dir=None):
    prefix = entry(entries, parent, folder=True)["path"] + "/" if parent else ""
    folders = []
    items = {}
    for key, item in entries.items():
        name = item["path"]
        if item["size"] is None:
            folders.append({"id": key, "path": name})
        elif legacy_dir and "modified" not in item and name.startswith(prefix):
            # The first library version recorded only job creation time.
            with contextlib.suppress(OSError):
                item["modified"] = (legacy_dir / key).stat().st_mtime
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
    return {**usage(entries), "path": prefix.rstrip("/"), "items": list(items.values()), "folders": folders}


def create(entries, name, size, created):
    ident = uuid.uuid4().hex
    entries[ident] = {"path": name, "size": size, "created": created}
    return ident


def publish(path, job, names, *, snapshots=None, downloads=None):
    """Commit a batch before dropping staging links. Never copy a previous job."""
    uid = job["owner"]
    legacy = snapshots is not None
    changes = spool.read(path / "changes.json", []) if legacy else []
    destination = job.get("destination", "").strip()
    if legacy and (destination.startswith(".") or "\\" in destination):
        destination = ""
    created = job["created"]
    history = (uid, job["kind"], destination) if legacy else None
    output = spool.work(path) / "output"
    folder = directory(spool.storage(path.parent), uid)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder, prefix=".publish-") as temp:
        prepared = {}
        for index, name in enumerate(names):
            source = output / name
            if not source.is_file() or source.is_symlink() or not source.resolve().is_relative_to(output.resolve()):
                if legacy:
                    continue
                raise FileNotFoundError()
            target = Path(temp) / str(index)
            try:
                os.link(source, target)
            except OSError as exc:
                if exc.errno not in (errno.EXDEV, errno.EOPNOTSUPP, errno.EPERM):
                    raise
                if shutil.disk_usage(folder).free < source.stat().st_size + spool.DISK_FLOOR:
                    raise OSError(errno.ENOSPC, "media storage full") from None
                shutil.copyfile(source, target)
            prepared[index] = (target, source.stat().st_mtime)
        with writing(path.parent, uid) as (_, entries):
            if (path / "purge").exists():
                return False
            existing = spool.read(path / "assets.json", [])
            if existing and all(key in entries for key in existing):
                return True
            paths = {item["path"]: key for key, item in entries.items()}
            free = usage(entries)["free"]
            ids, links = [], []
            for index, name in enumerate(names):
                if index not in prepared:
                    ids.append(None)
                    continue
                source, modified = prepared[index]
                size = source.stat().st_size
                prefix = ""
                relative = PurePosixPath(destination, name)
                for part in relative.parts[:-1]:
                    prefix += part
                    if prefix in paths and entries[paths[prefix]]["size"] is not None:
                        raise Conflict()
                    if prefix not in paths:
                        paths[prefix] = create(entries, prefix, None, created)
                    prefix += "/"
                target = prefix + relative.name
                if legacy and index < len(changes) and changes[index] == "inherited":
                    previous = snapshots.get(history, {}).get(name)
                    if previous in entries:
                        ids.append(previous)
                        continue
                free -= size
                if free < 0 and not legacy:
                    raise Full()
                n = 1
                while target in paths:
                    n += 1
                    target = f"{prefix}{relative.stem} ({n}){relative.suffix}"
                ident = create(entries, target, size, created)
                entries[ident]["modified"] = modified
                paths[target] = ident
                ids.append(ident)
                links.append((source, folder / ident))
            if downloads:
                # Resume checks these IDs against the committed index before skipping a download.
                spool.write(path / "downloaded.json", [[*downloads[name], key] for name, key in zip(names, ids)
                                                        if name in downloads])
            spool.write(path / "assets.json", ids)
            spool.write(directory(path.parent, uid) / ".publishing.json", [target.name for _, target in links])
            for source, target in links:
                os.replace(source, target)
    if legacy:
        snapshots[history] = dict(zip(names, ids))
    shutil.rmtree(output, ignore_errors=True)
    return True


def selected(entries, ids):
    """Only siblings can be selected together. Include descendants once for ZIP and delete."""
    if len(set(ids)) != len(ids) or len({entries[key]["path"].rpartition("/")[0] for key in ids}) != 1:
        raise Conflict()
    paths = {entries[key]["path"] for key in ids}
    return {key: item for key, item in entries.items()
            if item["path"] in paths or any(str(p) in paths for p in PurePosixPath(item["path"]).parents)}


def change(root, uid, action, ids=(), parent="", name=""):
    with writing(root, uid) as (_, entries):
        prefix = entry(entries, parent, folder=True)["path"] + "/" if parent else ""
        now = time.time()
        if parent and action != "delete":
            entries[parent]["modified"] = now
        if action == "mkdir":
            if any(item["path"] == prefix + name for item in entries.values()):
                raise Conflict()
            return create(entries, prefix + name, None, now)
        batch = selected(entries, ids)
        old = entries[ids[0]]["path"].rpartition("/")[0]
        if old:
            for item in entries.values():
                if item["path"] == old:
                    item["modified"] = now
                    break
        if action == "move":
            if parent in batch:
                raise Conflict()
            paths = {item["path"] for key, item in entries.items() if key not in batch}
            for item in batch.values():
                new = prefix + item["path"].removeprefix(old + "/" if old else "")
                if new in paths or len(PurePosixPath(new).parts) > 32:
                    raise Conflict()
                item["path"] = new
            return
        if action != "delete":
            raise ValueError(action)
        for key in batch:
            del entries[key]


def purge(root, uid):
    folder = directory(root, uid)
    if folder.is_dir():
        with writing(root, uid) as (_, entries):
            for base in {folder, directory(spool.storage(root), uid)}:
                if base.is_dir():
                    for item in base.iterdir():
                        if spool.IDENT.fullmatch(item.name) and item.name not in entries:
                            item.unlink(missing_ok=True)
            entries.clear()
