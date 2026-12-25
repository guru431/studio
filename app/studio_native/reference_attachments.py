"""Разбор старых результатов документов и аннотации сохранённых файлов."""
import re

OUTPUT_PATH = re.compile(r"\AГотово: (out/[^/\\\r\n]{1,255}?\.[a-z0-9]+)(?=$| \(| — |\n)", re.IGNORECASE)


def valid_output(path, tool, tools):
    return (isinstance(path, str) and path.isprintable() and path.startswith("out/") and path.count("/") == 1
            and "\\" not in path and 4 < len(path) <= 259 and path.lower().endswith(tools.get(tool, ())))


def document_result(tool, text, tools):
    """Spark сообщает путь созданного документа первой строкой ответа инструмента."""
    extensions = tools.get(tool)
    match = OUTPUT_PATH.match(text.split("\n", 1)[0]) if extensions else None
    if match is None:
        return None
    path = match[1]
    if not valid_output(path, tool, tools):
        return None
    return {"path": path, "name": path.removeprefix("out/"), "mime": "application/octet-stream"}


def chat_previews(step, preview):
    files = []
    for entry in step["files"]:
        if not isinstance(entry, dict):
            continue
        kind = preview(entry.get("name", ""), entry.get("mime", "")) if entry.get("local_media") else ""
        local = entry.get("local_media")
        files.append(entry | ({"project_media_id": local} if local else {})
                     | ({"preview_kind": kind} if kind in ("html", "svg", "pdf", "text") else {}))
    return {**step, "files": files}


def consent_view(data, stamps, refused):
    out = {}
    for sid, current in stamps:
        value = data.get(str(sid))
        if value == current:
            out[str(sid)] = "allowed"
        elif value == refused + current:
            out[str(sid)] = "refused"
    return out
