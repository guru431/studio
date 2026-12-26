"""Эталон поиска, загрузок, корзины и состава ZIP в проектах чата."""
import re
import unicodedata

from .reference_export import media_names
from .reference_project_tree import project_name
from .reference_storage import file_timestamp, preview_kind, stored_preview_kind


def project_file_kind(name, mime, office, media, text):
    suffix = name.lower().rpartition(".")[2] if "." in name else ""
    if "." + suffix in office:
        return "office"
    if suffix in ("markdown", "mdown"):
        return "text"
    return stored_preview_kind(name, mime, media, text)


def project_breadcrumb(row, pid, entry):
    path, labels = [], []
    while row is not None:
        path.append(row["id"])
        labels.append(row["name"])
        row = entry(pid, row["parent_id"]) if row["parent_id"] else None
    return {"path": "/".join(reversed(path)), "label": "/".join(reversed(labels))}


def project_chat_matches(items, rows, query, visible, folder, page):
    for row in rows:
        if query in row["download_name"].casefold() and visible(row["user_id"], row["id"]):
            items.append({"path": f"{folder}/chat-{row['id']}", "label": row["download_name"]})
        if len(items) > page:
            break


def project_search_page(items, page, counters):
    return {"items": items[:page], "more": len(items) > page, "complete": not (counters["pending"] or counters["failed"]),
            **({"index": counters} if any(counters.values()) else {})}


def project_chat_folder(entries, rows, folder):
    sizes = [row["size"] for row in rows]
    if sizes:
        entries.insert(0, {"id": folder, "dir": True, "from_chat": True,
                           "size": sum(sizes), "files": len(sizes), "folders": 0})


def project_block(header, root, maximum, block):
    match = re.fullmatch(r"bytes ([0-9]{1,10})-([0-9]{1,10})/([0-9]{1,10})", header)
    if not match or not re.fullmatch("[0-9a-f]{64}", root):
        return None
    start, end, size = map(int, match.groups())
    if 0 <= start <= end < size <= maximum and start % block == 0 and end == min(start+block, size)-1:
        return start, end, size


def project_upload_headers(name, length, raw_mtime, maximum, media, text):
    if length.isascii() and length.isdecimal() and (len(length) > 10 or int(length) > maximum):
        return None
    kind = preview_kind(name, media, text)
    mime = kind if kind in media.values() else "application/octet-stream"
    mtime = file_timestamp(int(raw_mtime) / 1000) if re.fullmatch(r"-?[0-9]{1,16}", raw_mtime) else None
    return mime, mtime


def project_selection(ids, maximum, chat):
    selection = list(dict.fromkeys(ids))
    pattern = r"chat-[0-9a-f]{32}" if chat else r"[0-9a-f]{32}"
    if 0 < (len(selection) if chat else len(ids)) <= maximum and all(re.fullmatch(pattern, item) for item in selection):
        return selection


def project_trash_groups(rows):
    groups = {}
    for row in rows:
        groups.setdefault(row["root_id"], []).append(row)
    return [group for key, group in groups.items() if group[0]["id"] == key]


def project_trash_cards(groups):
    return {"items": [{"id": group[0]["id"], "name": group[0]["name"], "deleted": group[0]["deleted"],
                       "files": sum(bool(r["media_id"]) for r in group), "bytes": sum(r["size"] or 0 for r in group)}
                      for group in groups]}


def project_archive_names(entries, rows, root, limit):
    names = {name.split("/", 1)[0].casefold() for name, _, _ in entries}
    label = "Файлы диалогов"
    while label.casefold() in names:
        label += "_"
    prefix = label + "/" if root else ""
    safe = [{"download_name": project_name(unicodedata.normalize("NFC", row["download_name"]), limit, True)} for row in rows]
    return [prefix + name for name in media_names(safe)]
