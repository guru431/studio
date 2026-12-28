"""Эталон файловых операций медиаворкера и хранилища."""
import os
import stat

from .reference_agent_json import json_bytes, json_decode


def spool_write(path, value, nonce):
    if not path.name or not nonce or not nonce.isascii() or not nonce.isalnum():
        raise ValueError("invalid name")
    data = json_bytes(value)
    temp = path.with_name(".tmp-" + nonce)
    fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def spool_open(path):
    path = path.absolute()
    if os.name == "posix":
        directory = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
        parent = os.open(path.anchor, directory)
        try:
            for part in path.parts[1:-1]:
                child = os.open(part, directory, dir_fd=parent)
                os.close(parent)
                parent = child
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        finally:
            os.close(parent)
    else:
        if any(node.is_symlink() or node.is_junction() for node in (path, *path.parents)):
            raise OSError("invalid file")
        fd = os.open(path, os.O_RDONLY | os.O_BINARY)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("invalid file")
    except BaseException:
        os.close(fd)
        raise
    return os.fdopen(fd, "rb")


def spool_read(path, default, opener):
    try:
        with opener(path) as stream:
            return json_decode(stream.read())
    except FileNotFoundError:
        return default


def spool_log(path, opener, limit):
    try:
        with opener(path) as stream:
            stream.seek(max(0, os.fstat(stream.fileno()).st_size - limit))
            return stream.read(limit)
    except OSError:
        return b""


def media_discard(paths):
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def media_save_parts(folder, parts, replace):
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for tmp, target, body in parts:
            tmp.write_bytes(body)
            replace(tmp, target)
    except OSError:
        media_discard(p for tmp, target, _ in parts for p in (tmp, target))
        raise


def media_file_row(db, uid, ident, require, error, gone):
    require(uid, ident)
    row = db.execute("SELECT id, rel_path, mime, has_thumb, download_name FROM media"
                     " WHERE id = ? AND user_id = ?", (ident, uid)).fetchone()
    if row is None:
        raise error(404, gone)
    return row
