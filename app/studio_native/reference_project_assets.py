"""Строки проектного архива и дерева ссылок, уровни папок и состав выбранных файлов."""
from .reference_export import media_names
from .reference_project_catalog import project_archive_names, project_selection


def folder_depth(pid, parent, entry, mkdir, limit):
    visited = set()
    while parent:
        if parent in visited:
            raise ValueError("folder")
        visited.add(parent)
        row = entry(pid, parent)
        if row["media_id"] is not None:
            raise ValueError("folder")
        parent = row["parent_id"]
    if mkdir and len(visited) >= limit:
        raise ValueError("depth")
    return len(visited)


def project_selected_rows(pid, ids, maximum, entry):
    selection = project_selection(ids, maximum, False)
    if selection is None:
        raise ValueError("неверный список файлов проекта")
    rows = [entry(pid, key) for key in selection]
    if len({row["parent_id"] for row in rows}) != 1:
        raise ValueError("выберите файлы и папки на одном уровне")
    return rows


def project_file_fields(row, chat):
    mid, name = ("id", "download_name") if chat else ("media_id", "name")
    if row is not None and row[mid] is not None:
        return row["user_id"], row[mid], row[name], row["mime"]


def project_visible_items(items, owner, protected, readable):
    result = []
    for item in items:
        if item["user_id"] != owner:
            continue
        mid = item["media_id"]
        if not mid or not protected(owner, mid) and readable(owner, owner, mid):
            result.append((item["id"], item["name"], mid))
    return result


def project_archive_chat(entries, rows, root, limit, assets, require, asset):
    if any(row["protected"] for row in rows):
        return False
    names = media_names(rows) if root is None else project_archive_names(entries, rows, root, limit)
    for name, row in zip(names, rows, strict=True):
        require(row["user_id"], row["id"])
        entries.append((name, asset(assets, row, row["id"]), row["created"]))
    return True
