"""Содержание выгрузки проектов, галереи MCP и итоговая опись."""


def takeout_project(user_id, project, entries, files, memory_on, memory):
    own = project["user_id"] == user_id
    card = {k: project[k] for k in ("id", "name", "description", "context", "memory_on", "inbox")} if own else {
        "id": project["id"], "name": "", "shared": True}
    rows = []
    for row in entries:
        item = {key: row[key] for key in ("id", "parent_id")}
        if row["user_id"] != user_id:
            item.update(name="folder-" + row["id"], file=None)
        else:
            item.update(name=row["name"], source_section=row["source_section"], file=files.get(row["media_id"]))
        rows.append(item)
    return card | {"memory_on": own and memory_on, "memory": memory if own and not project["inbox"] else [], "files": rows}


def takeout_gallery(page, files, collect, columns):
    items = []
    sources = set()
    for row in page:
        file = files.get(row["media_id"])
        if row["media_id"] and file is None:
            continue
        item = collect(row) | {"file": file}
        for column in columns[1:]:
            reference = files.get(row[column])
            item[column.removesuffix("_media_id") + "_file"] = reference
            if reference is None:
                item[column] = None
        items.append(item)
        sources.add(row["server_id"])
    return items, sources


def takeout_tree(projects):
    tree = {"projects": 0, "folders": 0, "files": 0}
    for project in projects:
        tree["projects"] += 1
        for item in project["files"]:
            tree["files" if item["file"] else "folders"] += 1
    return tree


def takeout_media_entry(row, path, size, digest):
    return {"path": path, "media_id": row["id"], "mime": row["mime"], "size": size,
            "sha256": digest, "download_name": row["download_name"], "created": row["created"]}


def takeout_manifest(version, now, user, sections, counts, listed, entries, missing):
    return {"format": "studio-export", "version": 1, "created": now, "schema": version,
            "user": user, "sections": list(sections), "counts": counts | {"files": len(listed)},
            "files": listed, "entries": entries, "missing": sorted(missing)}


def export_limits(exports, uid, now, ttl, keep):
    if uid is None:
        remove = [t for t, (_, _, at) in exports.items() if now - at > ttl]
    else:
        remove = [t for t, (owner, _, _) in exports.items() if owner == uid][:-keep]
    for token in remove:
        del exports[token]


def export_options(requested, sections):
    if not requested or any(s not in sections for s in requested):
        raise ValueError("sections")
    return tuple(s for s in sections if s in requested)
