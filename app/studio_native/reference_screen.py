"""Область блокировки по адресу запроса и по данным разделов."""


def lock_sections(value, sections):
    if not value or ("*" in value and value != ["*"]) or any(section not in (*sections, "*") for section in value):
        raise ValueError("выберите всё приложение или хотя бы один раздел")
    return list(dict.fromkeys(value))


def lock_route(path, method, selected, sections, cross, open_get, open_post):
    def protected(name):
        return "*" in selected or name == "security" or name in selected

    if protected(None):
        return True
    path = path.rstrip("/")
    pieces = path.split("/")
    head = pieces[2] if len(pieces) > 2 else ""
    section = {"chats": "chat", "chat-projects": "chat", "mcp": "chat", "attachments": "chat", "roles": "chat", "memory": "chat", "knowledge": "chat",
               "images": "photo", "presets": "photo", "videos": "video", "transcripts": "transcribe", "transcribe": "transcribe",
               "voices": "speech", "speeches": "speech", "speech": "speech", "ocr": "ocr",
               "translate": "translate", "cleaner": "cleaner", "code": "code", "agents": "code", "owui": "owui",
               "media-workbench": "media"}.get(head)
    if path == "/api/cleaner/manual/access" and method != "GET":
        return True
    if head == "mcp" and pieces[3:4] == ["servers"] and pieces[5:6] == ["jobs"]:
        return True
    if target := cross.get((head, pieces[-1])):
        if protected(target):
            return True
    if head == "translate" and pieces[3:4] == ["scans"] and len(pieces) > 4:
        return protected("translate") or protected("ocr") or ("scan", pieces[4])
    if section == "ocr" and not protected(section) and len(pieces) > 3:
        return ("scan", pieces[3])     # документ закрытого чата или перевода
    if section is not None:
        return protected(section)
    if path.startswith("/api/mcp-tools/servers/"):
        return True  # настройка моделей подключения затрагивает разные разделы
    if head in ("sections", "mcp-tools") and len(pieces) > 3:
        return pieces[3] not in sections or protected(pieces[3])
    if head == "media" and len(pieces) > 3 and pieces[3] != "archives":
        return ("media", pieces[3])
    if method == "GET":
        if head == "connections" and len(pieces) == 5:
            if pieces[4] == "token":
                return protected("chat")
            return pieces[4] not in ("models", "profile")
        return path not in open_get and not (head == "skills" and len(pieces) == 4)
    return method != "POST" or path not in open_post


def shared_media_scope(rows, sources):
    found, scans = set(), []
    for row in rows:
        if row["item_kind"] == "scans":
            scans.append(row["item_id"])
        elif row["item_kind"] == "speech_chats":
            found.add("speech")
        elif row["item_kind"]:
            found |= {section for section, tables in sources.items()
                      if any(table == row["item_kind"] for table, _ in tables)}
        else:
            found.add("chat" if row["chat_id"] else "code")
    return found, scans


def locked_item_kinds(closed, sources):
    item_kinds = {table for section in closed for table, _ in sources.get(section, ())}
    if "speech" in closed:
        item_kinds.add("speech_chats")
    return item_kinds
