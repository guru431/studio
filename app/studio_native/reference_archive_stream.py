"""Ленивое чтение записей и проверки перед выдачей медиа в ZIP."""
from .reference_export_state import takeout_gallery
from .reference_file_blocks import zip_sums
from .reference_history_sources import archive_dialog_ids, archive_media_location


def ArchiveRecords(db, uid, sections, files, registry, callbacks):
    tables, galleries, protected = registry
    projects, chat, pages, gallery_pages, workspace = callbacks
    if "chat" in sections:
        for project in projects(uid, files):
            yield f"projects/{project['id']}.json", project, None, None, None
        for cid in files.chats(archive_dialog_ids(db, uid)):
            item = chat(uid, cid, files)
            if item is not None:
                yield files.chat(cid), item, cid, None, None
    for section, (name, collect) in tables.items():
        if section in sections:
            files.start(name)
            for n, page in enumerate(pages(name, uid), 1):
                items = collect(uid, page, files)
                yield files.page(name, n, len(items)), items, None, None, name if name in protected else None
    for section, (name, query, collect, columns) in galleries.items():
        if section in sections:
            files.start(name)
            for n, page in enumerate(gallery_pages(uid, query), 1):
                items, ids = takeout_gallery(page, files, collect, columns)
                yield files.page(name, n, len(items)), items, None, ids, None
    if "code" in sections:
        yield "code_chats/workspace.json", workspace(uid), None, None, None


def archive_pack(value, encode):
    data = value if isinstance(value, bytes) else encode(value)
    crc, _, digest = zip_sums((data,), True)
    return data, crc, digest


def archive_source(db, uid, files, row, directory, protected):
    if protected(uid, row["id"]):
        return None
    live = archive_media_location(db, row["id"], uid)
    if live is None:
        files.absent(row["id"])
        return None
    return directory / live["rel_path"]


def archive_file_header(uid, files, row, paths, out, sums, protected):
    if protected(uid, row["id"]):
        return None
    crc, size = sums
    if row["size"] != size:
        files.absent(row["id"])
        return None
    return out.entry(paths[row["id"]], row["created"], crc, size)
