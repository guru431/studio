"""Эталон общих проектов чата и библиотеки навыков."""
from .reference_digests import sha256_bytes
from .reference_dialogs import human_text, skill_mark


def chat_project_fields(body, inbox_name):
    name = body.name.strip() if inbox_name is None else inbox_name
    if inbox_name is None and (not name or name.casefold() == "без проекта"):
        return None
    return name, body.description.strip(), body.context.strip(), body.memory_on


def chat_project_card(row, personal_memory):
    return {key: row[key] for key in ("id", "name", "description", "context", "created")} | {
        "inbox": bool(row["inbox"]), "memory_on": personal_memory if row["inbox"] else bool(row["memory_on"])}


def chat_project_list(rows, uid, personal_memory):
    return {"items": [(chat_project_card(row, personal_memory) | {"member_count": row["members"]}
                       if uid == row["user_id"] else
                       {key: row[key] for key in ("id", "name", "description", "created", "role")} | {"inbox": False})
                      | {"pinned": bool(row["pinned"])} for row in rows]}


def chat_member_preview(dialogs, files, total, offset, maximum, role):
    return {"dialogs": [dict(row) for row in dialogs], "files": files[offset:offset + maximum],
            "dialog_count": total, "file_count": len(files), "page_size": maximum, "write": role == "editor"}


def shared_dialog(title, messages):
    visible = []
    for message in messages:
        item = {"role": message["role"], "content": message["content"]}
        if message["skill"]:
            mark = skill_mark(message["skill"])
            item["skill"] = mark["name"] if mark is not None else None
            item["content"] = human_text(message) if item["skill"] else ""
        visible.append(item)
    return {"title": title, "messages": visible}


def library_text(text, required):
    if required and not text.strip():
        raise ValueError("blank")
    if "\0" in text or any(0xD800 <= ord(c) <= 0xDFFF for c in text):
        raise ValueError("bad character")
    return text


def library_role_defaults(builtin, now):
    return [(lang, name, text, position, key, now, now) for lang, items in builtin.items()
            for position, (key, name, text) in enumerate(items)]


def library_skill_defaults(lang, items, existing, keys, maximum):
    start = 0
    if existing is not None:
        start = max((s["position"] for s in existing), default=-1) + 1
        have = {s["builtin"] for s in existing}
        items = [b for b in items if b.key in keys and b.key not in have][:max(0, maximum - len(existing))]
    return [(b.key, lang, b.name, b.description, b.text, b.scope, int(b.quick), int(b.parts), position)
            for position, b in enumerate(items, start)]


def project_file_bindings(uid, message_id, saved, names, ids, now):
    attachments = [(name, mid) for name, (_, mid) in zip(names, saved, strict=True)]
    return ([(name, mid, uid) for name, mid in attachments],
            [(file_id, uid, message_id, name, mid, now, original)
             for file_id, (name, mid), (original, _) in zip(ids, attachments, saved, strict=True)])


def project_trash_bindings(rows, archived, now, uid, pid):
    return [(archived[r["id"]], archived[r["root"]], now, uid, pid, r["user_id"],
             archived.get(r["parent_id"], r["parent_id"]), r["name"], r["created"],
             r["mtime"], r["media_id"], r["source_section"], r["sources"], r["ttl_days"]) for r in rows]


def project_upload_mode(partial, uid, key, start, maximum):
    item = partial.get(uid)
    if item and item["busy"]:
        return "busy"
    if not item or item["key"] != key:
        reserved = sum(v["key"][3] for owner, v in partial.items() if owner != uid)
        if start or (not item and len(partial) >= 64) or reserved + key[3] > 4 * maximum:
            return "reject"
        return "new"
    return "resume"


def project_block_action(item, raw, start, block):
    if start > item["offset"]:
        return "retry", None
    digest = sha256_bytes(raw)
    if start < item["offset"]:
        if item["hashes"][start // block] != digest:
            return "mismatch", None
        return "repeat", None
    return "append", digest


def project_chat_selection(items, selection):
    rows = {f"chat-{row['id']}": row for row in items}
    if any(key not in rows or rows[key]["protected"] for key in selection):
        return None
    return [rows[key] for key in selection]


def project_zip_tree(rows, children, asset, selected):
    entries = []
    parents = set()

    def append(items, prefix, strict):
        for row in items:
            name = prefix + row["name"]
            timestamp = row["created"] if row["mtime"] is None else row["mtime"]
            mid = row["media_id"]
            if mid is None:
                entries.append((name + "/", None, timestamp))
                if row["id"] in parents:
                    raise RecursionError("project folder cycle")
                parents.add(row["id"])
                append(children(row["id"]), name + "/", False)
                parents.remove(row["id"])
            elif (file := asset(row, mid, strict)) is not None:
                entries.append((name, file, timestamp))

    append(rows, "", selected)
    return entries
