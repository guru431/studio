"""Persistent per-account Media folders on the private workbench volume.

Only opaque IDs address files on disk. Moving folders changes the index, so a job's
result links and an editor's selection survive a move. Tools never see this directory.
"""
import contextlib
import os
import shutil
import threading
import time
import uuid
from pathlib import PurePosixPath

import media_spool as spool

LOCK = threading.Lock()


class Full(Exception):
    pass


class Conflict(Exception):
    pass


def directory(root, uid):
    return root / "library" / str(int(uid))


def read(root, uid):
    return spool.read(directory(root, uid) / "index.json", {})


@contextlib.contextmanager
def writing(root, uid):
    folder = directory(root, uid)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with LOCK, (folder / ".lock").open("a") as lock:
        if os.name == "posix":  # Docker web and worker have separate processes.
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        entries = read(root, uid)
        previous = {key for key, row in entries.items() if row["size"] is not None}
        try:
            yield folder, entries
            spool.write(folder / "index.json", entries)
        except BaseException:
            for key, row in entries.items():
                if key not in previous and row["size"] is not None:
                    (folder / key).unlink(missing_ok=True)
            raise
        for key in previous - entries.keys():
            (folder / key).unlink(missing_ok=True)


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
    target = directory(root, uid) / ident
    if not target.is_file():
        raise KeyError(ident)
    return target, PurePosixPath(item["path"]).name


def children(entries, parent=""):
    prefix = entry(entries, parent, folder=True)["path"] + "/" if parent else ""
    items, folders = [], []
    for key, item in entries.items():
        name = item["path"]
        if item["size"] is None:
            folders.append({"id": key, "path": name})
        if name.startswith(prefix) and "/" not in name[len(prefix):]:
            items.append({"id": key, "name": name[len(prefix):], **item})
    return {**usage(entries), "path": prefix.rstrip("/"), "items": items, "folders": folders}


def create(entries, name, size, created):
    ident = uuid.uuid4().hex
    entries[ident] = {"path": name, "size": size, "created": created}
    return ident


def publish(path, job, names, *, snapshots=None):
    """Commit a batch before dropping staging links. Never copy a previous job."""
    uid = job["owner"]
    legacy = snapshots is not None
    changes = spool.read(path / "changes.json", []) if legacy else []
    destination = job.get("destination", "").strip()
    if legacy and (destination.startswith(".") or "\\" in destination):
        destination = ""
    created = job["created"]
    history = (uid, job["kind"], destination) if legacy else None
    with writing(path.parent, uid) as (folder, entries):
        if (path / "purge").exists():
            return False
        existing = spool.read(path / "assets.json", [])
        if existing and all(key in entries for key in existing):
            return True
        paths = {item["path"]: key for key, item in entries.items()}
        free = usage(entries)["free"]
        ids, links = [], []
        for index, name in enumerate(names):
            source = path / "output" / name
            if (not source.is_file() or source.is_symlink()
                    or not source.resolve().is_relative_to((path / "output").resolve())):
                if legacy:
                    ids.append(None)
                    continue
                raise FileNotFoundError()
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
            paths[target] = ident
            ids.append(ident)
            links.append((source, folder / ident))
        spool.write(path / "assets.json", ids)
        for source, target in links:
            os.link(source, target)
    if legacy:
        snapshots[history] = dict(zip(names, ids))
    shutil.rmtree(path / "output", ignore_errors=True)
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
        if action == "mkdir":
            if any(item["path"] == prefix + name for item in entries.values()):
                raise Conflict()
            return create(entries, prefix + name, None, time.time())
        batch = selected(entries, ids)
        if action == "move":
            if parent in batch:
                raise Conflict()
            old = entries[ids[0]]["path"].rpartition("/")[0]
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
            for item in folder.iterdir():
                if spool.IDENT.fullmatch(item.name) and item.name not in entries:
                    item.unlink(missing_ok=True)
            entries.clear()
