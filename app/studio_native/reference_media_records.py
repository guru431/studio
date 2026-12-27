"""Учёт записей медиатеки, очередь удаления и временные архивы."""
from datetime import datetime, timezone

from .reference_export import media_names


def media_storage_path(uid, mime, ident, now, extensions):
    day = datetime.fromtimestamp(now, timezone.utc)
    return ident, f"u{uid}/{day:%Y}/{day:%m}/{ident}{extensions.get(mime, '.bin')}"


def media_purge_values(uid, rows, now):
    return [(media_id, uid, rel, now()) for media_id, rel in rows]


def media_waiting_filter(uid, saving):
    saving = list(saving)
    conds, args = (["user_id = ?"], [uid]) if uid is not None else ([], [])
    if saving:
        conds.append(f"media_id NOT IN ({', '.join('?' * len(saving))})")
        args += saving
    return (f"WHERE {' AND '.join(conds)}" if conds else ""), args


def media_orphan_batch(rows, saving, now):
    victims = [r for r in rows if r["id"] not in saving]
    return ([(r["id"], r["user_id"], r["rel_path"], now()) for r in victims],
            [(r["id"],) for r in victims], [(r["id"], r["rel_path"]) for r in victims])


def media_archive_expire(archives, now, ttl):
    for token in [t for t, (_, _, at) in archives.items() if now - at > ttl]:
        del archives[token]


def media_archive_create(archives, uid, token, rows, now, keep):
    archives[token] = (uid, [row["id"] for row in rows], now)
    for old in [t for t, (owner, _, _) in archives.items() if owner == uid][:-keep]:
        del archives[old]
    return {"id": token, "files": len(rows)}


def media_archive_get(archives, uid, token, now, ttl):
    held = archives.get(token)
    if held is None or held[0] != uid or now - held[2] > ttl:
        return None
    return held[1]


def media_archive_entries(rows, directory):
    entries = [(name, directory / row["rel_path"], row["created"]) for name, row in zip(media_names(rows), rows)]
    assets = {}
    for (_, path, _), row in zip(entries, rows, strict=True):
        assets.setdefault(path, []).append(row["id"])
    return entries, assets


def library_unpublished(entries, previous):
    return [key for key, row in entries.items() if key not in previous and row["size"] is not None]


def library_item(entries, ident, folder):
    item = entries[ident]
    if folder != (item["size"] is None):
        raise KeyError(ident)
    return item


def library_destination(job, legacy):
    destination = job.get("destination", "").strip()
    if legacy and (destination.startswith(".") or "\\" in destination):
        destination = ""
    history = (job["owner"], job["kind"], destination) if legacy else None
    return destination, history


def library_committed(existing, entries):
    return bool(existing) and all(key in entries for key in existing)


def library_transfers(prepared, folder, ids, copies):
    links = [(prepared[i][0], folder / ids[i]) for i in copies]
    return links, [target.name for _, target in links]
