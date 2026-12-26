"""Индекс личной медиатеки и имена при скачивании."""
from urllib.parse import quote

from .reference_downloads import library_move


def library_publish(entries, files, created, free, create):
    paths = {item["path"]: key for key, item in entries.items()}
    ids, copies = [], []
    for index, file in enumerate(files):
        if file is None:
            ids.append(None)
            continue
        relative, size, modified, previous = file
        prefix = ""
        for part in relative.parts[:-1]:
            prefix += part
            if prefix in paths and entries[paths[prefix]]["size"] is not None:
                raise ValueError("conflict")
            if prefix not in paths:
                paths[prefix] = create(entries, prefix, None, created)
            prefix += "/"
        target = prefix + relative.name
        if previous in entries:
            ids.append(previous)
            continue
        if free is not None:
            free -= size
            if free < 0:
                raise ValueError("quota")
        n = 1
        while target in paths:
            n += 1
            target = f"{prefix}{relative.stem} ({n}){relative.suffix}"
        ident = create(entries, target, size, created)
        entries[ident]["modified"] = modified
        paths[target] = ident
        ids.append(ident)
        copies.append(index)
    return ids, copies


def library_change(entries, batch, action, parent, prefix, old, name, now, create):
    if parent and action != "delete":
        entries[parent]["modified"] = now
    if action == "mkdir":
        if any(item["path"] == prefix + name for item in entries.values()):
            raise ValueError("conflict")
        return create(entries, prefix + name, None, now)
    if old:
        for item in entries.values():
            if item["path"] == old:
                item["modified"] = now
                break
    if action == "move":
        new_paths = library_move(entries, batch, parent, prefix, old)
        for key, path in new_paths.items():
            batch[key]["path"] = path
        return
    if action != "delete":
        raise ValueError(action)
    for key in batch:
        del entries[key]


def library_archive(batch, parent):
    return [(row["path"].removeprefix(parent + "/" if parent else "") + ("/" if row["size"] is None else ""),
             None if row["size"] is None else key, row["created"]) for key, row in batch.items()]


def completed_downloads(previous, current, entries):
    completed = {(index, video): asset for index, video, asset in previous + current if asset in entries}
    return [[index, video, asset] for (index, video), asset in completed.items()]


def media_disposition(name):
    plain = "".join(ch if " " <= ch <= "~" and ch not in '"\\' else "_" for ch in name) or "file"
    header = f'attachment; filename="{plain}"'
    if plain != name:
        header += f"; filename*=UTF-8''{quote(name, safe='')}"
    return header
