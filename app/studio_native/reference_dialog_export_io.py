"""Чтение версий, подготовка исходника PDF, ожидание конвертера и сверка публикаций."""
import hashlib
import os
import subprocess
from .reference_share_views import share_comparison


def dialog_diff_read(paths, limit):
    def source(path):
        with path.open("rb") as file:
            chunk = file.read(limit + 1)
        if len(chunk) > limit:
            return None
        return chunk.decode("utf-8-sig")

    try:
        return [source(path) for path in paths]
    except (OSError, UnicodeDecodeError):
        return None


def dialog_pdf_source(path, document):
    with open(path, "x", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
        file.write(document)


def dialog_pdf_wait(process, timeout, cancel, monotonic):
    deadline = monotonic() + timeout
    while process.poll() is None:
        left = deadline - monotonic()
        if left <= 0 or cancel is not None and cancel.is_set():
            return False
        try:
            process.wait(timeout=min(0.25, left))
        except subprocess.TimeoutExpired:
            pass
    return True


def dialog_pdf_cleanup(root, pauses, remove, sleep):
    for pause in pauses:
        try:
            remove(root)
            return
        except FileNotFoundError:
            return
        except OSError:
            sleep(pause)
    remove(root, ignore_errors=True)


def dialog_share_update(current, expected, refresh, body, data, handlers):
    snapshot, raw, transcript = data
    decrypt, published, encode, invalid = handlers
    if (current["id"] if current else None) != (expected["id"] if expected else None):
        return "changed"
    if not refresh:
        return None
    if current is None:
        return "gone"
    try:
        decrypt(current["token_enc"])
        if not (body.preview or body.expected_snapshot):
            return None
        previous = published(current)
    except invalid:
        return "invalid"
    version = hashlib.sha256((current["id"] + encode(previous) + raw).encode()).hexdigest()
    if body.preview:
        return share_comparison(previous, snapshot, version, transcript)
    return None if version == body.expected_snapshot else "changed"


def dialog_archive_source(uid, sid, stamp, aid, mime, rules, handlers):
    ids, types = rules
    row, fingerprint, denied = handlers
    if type(sid) is not int or not isinstance(aid, str) or not ids.fullmatch(aid):
        return None
    try:
        server = row(uid, sid)
    except denied:
        return None
    if not server["enabled"] or fingerprint(server["secret_enc"]) != stamp:
        return None
    return server, mime if mime in types else "application/octet-stream"
