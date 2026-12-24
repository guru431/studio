"""Tools enabled by explicit commands in the current user's message, scoped to a private project."""
import asyncio
from fnmatch import fnmatchcase
import json
import re
from pathlib import PurePosixPath

import httpx

from fastapi import HTTPException

import chat_documents
import chat_project_files as files
import chat_projects
import chat_tables
import documents
import knowledge_records
import library_search
import lock_policy
import media
import office_tools
import state
import upstream


def spec(name, description, required=(), **props):
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": props, "required": list(required)}}}


NAME = {"type": "string", "maxLength": 180}
PATH = {"type": "string", "maxLength": 2048}
SPECS = [
    spec("list_files", "Показать до 300 своих файлов этого проекта, рекурсивно. path — папка, mask — например *.pdf.",
         path=PATH, mask=NAME),
    spec("write_text_file", "Записать точный текст в новый TXT. append_to — путь к TXT, к копии которого добавить текст.",
         ("filename", "text"), filename=NAME, text={"type": "string"}, append_to=PATH),
    spec("pack_archive", "Собрать ZIP из указанных путей файлов и папок проекта, сохранить в результатах.",
         ("filename", "paths"), filename=NAME, paths={"type": "array", "items": PATH, "minItems": 1, "maxItems": 300}),
    spec("kb_file", "Приложить оригинал документа базы знаний по id, указанному пользователем.",
         ("document_id",), document_id={"type": "string"}),
    spec("torrent_file", "Вложить общедоступный .torrent или показать magnet. Код поиска и номер задаёт пользователь.",
         ("search_id", "row"), search_id={"type": "string"}, row={"type": "integer", "minimum": 1, "maximum": 25}),
    spec("book_file", "Вложить книгу по коду и номеру из разрешённой выдачи библиотеки.",
         ("search_id", "row"), search_id={"type": "string"}, row={"type": "integer", "minimum": 1, "maximum": 25}),
    spec("list_jobs", "Вывести статусы и время последних заданий пользователя.",
         limit={"type": "integer", "minimum": 1, "maximum": 50}),
    spec("job_status", "Проверить состояние задания пользователя по id.", ("id",), id=NAME),
]
NAMES = {s["function"]["name"] for s in SPECS}


def commands(task):
    if chat_tables._restricted(task):
        return set()
    text = chat_documents._request_text(task)
    match = re.match(r"\s*/?([a-z_]+)(?:\s|$)", text)
    return {match[1]} if match and match[1] in NAMES else set()


def project(task):
    row = state.DB.execute("SELECT project_id FROM chats WHERE user_id=? AND id=? AND deleted IS NULL AND protected_used=0",
                           (task.user_id, task.chat_id)).fetchone()
    if not row or not chat_projects.owned(task.user_id, row[0]) or state.DB.execute(
            "SELECT 1 FROM chat_project_members WHERE project_id=?", (row[0],)).fetchone():
        raise ValueError()
    return row[0]


def entries(uid, pid, parent=None, prefix=""):
    for row in files._children(pid, parent):
        name = row["name"]
        if name.startswith(".") or name in {"__MACOSX", "__pycache__"}:
            continue
        path = prefix + name
        mid = row["media_id"]
        if not mid:
            yield from entries(uid, pid, row["id"], path + "/")
        elif (row["user_id"] == uid and row["size"] is not None and files._visible(uid, mid)
              and not files.protected_media(uid, mid)):
            yield path, row


def selected(task, pid, paths):
    if not isinstance(paths, list) or not 1 <= len(paths) <= 300 or not all(isinstance(p, str) and p for p in paths):
        raise ValueError()
    result = {}
    seen = set()
    size = 0
    for name, row in entries(task.user_id, pid):
        matches = {p for p in paths if name == p or name.startswith(p.rstrip("/") + "/")}
        if matches:
            seen.update(matches)
            size += row["size"]
            if size > documents.DOC_MAX or len(result) >= 300:
                raise ValueError()
            result[name] = row["media_id"]
    if seen != set(paths):
        raise ValueError()
    return result


async def call(task, action, args):
    step = {"kind": "document"}
    if action not in commands(task):
        return step | {"error": "Укажите команду в начале сообщения."}
    try:
        uid = task.user_id
        pid = project(task)
        if action in ("list_jobs", "job_status"):
            import jobs
            limit = args.get("limit", 10)
            ident = args.get("id") if action == "job_status" else ""
            if type(limit) is not int or not 1 <= limit <= 50 or not isinstance(ident, str) or action == "job_status" and not ident:
                raise ValueError()
            items = await jobs.history(uid, lock_policy.RESTRICTED.get(), limit, ident=ident)
            # Do not send logs, titles, filenames or details to the model.
            safe = [{k: row.get(k) for k in ("id", "section", "state", "started", "finished")} for row in items]
            return step | {"text": json.dumps(safe)}
        if action == "list_files":
            mask, path = args.get("mask", "*"), args.get("path", "").strip("/")
            if not isinstance(mask, str) or len(mask) > 180:
                raise ValueError()
            rows = []
            for name, row in entries(uid, pid):
                if (not path or name.startswith(path + "/")) and fnmatchcase(row["name"].casefold(), mask.casefold()):
                    rows.append({"path": name, "size": row["size"]})
                    if len(rows) == 300:
                        break
            return step | {"text": json.dumps(rows, ensure_ascii=False)}
        if action in ("book_file", "torrent_file"):
            code, number = args["search_id"], args["row"]
            expected = chat_documents._request_text(task).strip().lstrip("/").split()
            if (not task._web_on() or not re.fullmatch("[a-f0-9]{12}", code) or type(number) is not int
                    or expected[:3] != [action, code, str(number)]):
                raise ValueError()
            if action == "torrent_file":
                magnet, data = await library_search.torrent(uid, code, number)
                if magnet:
                    return step | {"text": magnet}
                name, mime = "download.torrent", "application/x-bittorrent"
            else:
                fmt, data = await library_search.download(uid, code, number)
                name, mime = "book." + fmt, "application/octet-stream"
        elif action == "kb_file":
            ident = args["document_id"]
            if not re.fullmatch("[a-f0-9]{32}", ident) or ident not in chat_documents._request_text(task):
                raise ValueError()
            doc, data = await knowledge_records.read_original(uid, ident)
            name, mime = doc["name"], "application/octet-stream"
        else:
            suffix = ".zip" if action == "pack_archive" else ".txt"
            name = files._name(args["filename"])
            if PurePosixPath(name).suffix.lower() != suffix:
                name = files._name(name + suffix)
            paths = args["paths"] if action == "pack_archive" else ([args["append_to"]] if args.get("append_to") else [])
            sources = selected(task, pid, paths) if paths or action == "pack_archive" else {}
            data_files = []
            for label, mid in sources.items():
                raw = await asyncio.to_thread(media.path(uid, mid).read_bytes)
                data_files.append((label, raw))
            if action == "pack_archive":
                data = await asyncio.to_thread(office_tools.packed, data_files)
                mime = "application/zip"
            else:
                if data_files and (len(data_files) != 1 or not data_files[0][0].lower().endswith(".txt")):
                    raise ValueError()
                prefix = documents._plain(data_files[0][1]) if data_files else ""
                data = (prefix + args["text"]).encode()
                if len(data) > 16 << 20:
                    raise ValueError()
                mime = "text/plain"

        def still_allowed():
            if pid != project(task):
                return False
            if action in ("book_file", "torrent_file"):
                return bool(task._web_on() and library_search.recall(uid, code))
            if action == "kb_file":
                knowledge_records.document(uid, ident)
                return True
            return not sources or sources == selected(task, pid, paths)

        names = await files.store_attachments(uid, task.chat_id, task.message_id, [(name, mime, data)],
                                              limit=chat_documents.MAX_FILES, finalize=still_allowed)
        return step | {"documents": 1, "text": "Под ответом доступен файл " + names[0]}
    except (ValueError, KeyError, TypeError, AttributeError, OSError, HTTPException, media.StorageError,
            documents.DocumentError, httpx.HTTPError, upstream.UpstreamRefused):
        return step | {"error": "Проверьте параметры, доступ к личному проекту и размер файлов."}
