"""Project folders and files, stored in Studio media. Files from chat history follow their chat."""
import asyncio
import hashlib
import json
import logging
from pathlib import PurePosixPath
import re
import sqlite3
import tempfile
import unicodedata
from typing import Any
import uuid
from urllib.parse import unquote, urlencode

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StrictBool
from starlette.concurrency import iterate_in_threadpool

import auth
import chat_projects
import clock
import documents
import forms
import knowledge
import lock_policy
import media
import my_files
import office_preview
import operations
import protected_policy
import state

router = APIRouter(prefix="/api/chat-projects/{pid}/files")
CHAT_FILES = "chats"
UPLOAD_MAX = media.LARGE_UPLOAD_MAX
DEPTH_MAX = 20
NAME_MAX = 180
PAGE = 100
SELECTION_MAX = 100
RESULTS_FOLDER = "Результаты чата"
INDEXER: asyncio.Task | None = None
INDEX_DIRTY = False
log = logging.getLogger("studio")
_ID = re.compile(r"[0-9a-f]{32}")
_MILLISECONDS = re.compile(r"-?[0-9]{1,16}")
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f]')
_RESERVED = re.compile(r"(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)", re.IGNORECASE)


class FolderIn(BaseModel):
    name: str = Field(max_length=NAME_MAX)
    parent: str | None = Field(None, max_length=64)
    reuse: bool = False


class ProjectPath(BaseModel):
    path: str = Field(max_length=(DEPTH_MAX + 1) * (NAME_MAX + 1))


class ImportFile(ProjectPath):
    size: int = Field(ge=0)


class ImportPreview(BaseModel):
    parent: str | None = Field(None, max_length=64)
    files: list[ImportFile] = Field(min_length=1, max_length=4000)


class SelectionIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=SELECTION_MAX)


class SearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=200)


class FileSearchIn(BaseModel):
    enabled: StrictBool


class SourceIn(BaseModel):
    media_id: str = Field(max_length=64)
    section: str = Field(max_length=32)
    parent: str | None = Field(None, max_length=64)


def _error(status, code, message):
    return HTTPException(status, {"code": code, "message": message})


def _name(raw: str) -> str:
    name = unicodedata.normalize("NFC", raw).strip()
    if not name or len(name) > NAME_MAX or name.endswith(".") or _UNSAFE.search(name) or _RESERVED.match(name):
        raise _error(422, "invalid", "недопустимое имя файла или папки")
    return name


def _source_name(raw: str) -> str:
    name = _UNSAFE.sub("_", unicodedata.normalize("NFC", raw)).strip(" .")[:NAME_MAX].rstrip(" .") or "file"
    return "_" + name[:NAME_MAX - 1] if _RESERVED.match(name) else name


def _entry(pid: str, item_id: str):
    row = state.DB.execute("SELECT f.*, m.rel_path, m.mime FROM chat_project_files f LEFT JOIN media m ON m.id = f.media_id"
                           " AND m.user_id = f.user_id WHERE f.project_id = ? AND f.id = ?"
                           " AND (f.expires_at IS NULL OR f.expires_at>?)", (pid, item_id, clock.NOW())).fetchone()
    if row is None:
        raise _error(404, "gone", "файл или папка не найдены")
    return row


def _folder(pid: str, parent: str | None, *, mkdir=False) -> int:
    depth = 0
    while parent:
        row = _entry(pid, parent)
        if row["media_id"] is not None:
            raise _error(404, "gone", "папка не найдена")
        depth += 1
        parent = row["parent_id"]
    if mkdir and depth >= DEPTH_MAX:
        raise _error(422, "invalid", "достигнут предел вложенности папок")
    return depth


def _touch_folder(pid, parent, when):
    if parent is not None:
        state.DB.execute("UPDATE chat_project_files SET mtime = ? WHERE id = ? AND project_id = ? AND media_id IS NULL",
                         (when, parent, pid))


def _insert(uid, pid, parent, name, mid=None, section=None, *, mtime=None):
    item_id = uuid.uuid4().hex
    now = clock.NOW()
    state.DB.execute("BEGIN")
    try:
        _add(item_id, uid, pid, parent, name, now, mid, section, mtime)
        state.DB.execute("COMMIT")
    except BaseException as exc:
        state.DB.execute("ROLLBACK")
        if isinstance(exc, sqlite3.IntegrityError) and exc.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_UNIQUE:
            raise _error(409, "exists", "файл или папка с таким именем уже есть") from None
        raise
    return {"id": item_id}


def _add(item_id, uid, pid, parent, name, now, mid=None, section=None, mtime=None):
    state.DB.execute("INSERT INTO chat_project_files(id, project_id, user_id, parent_id, name, name_key, created,"
                     " media_id, source_section, mtime) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (item_id, pid, uid, parent, name, name.casefold(), now, mid, section, now if mid is None else mtime))
    _touch_folder(pid, parent, now)
    if mid is not None:
        index_project_files(pid)


def _available_name(pid, parent, raw):
    name = _source_name(raw)
    if not state.DB.execute("SELECT 1 FROM chat_project_files WHERE project_id=? AND parent_id IS ? AND name_key=?",
                            (pid, parent, name.casefold())).fetchone():
        return name
    stem, dot, extension = name.rpartition(".")
    if not stem or len(extension) > 24:
        stem, dot, extension = name, "", ""
    names = {row[0] for row in state.DB.execute(
        "SELECT name_key FROM chat_project_files WHERE project_id=? AND parent_id IS ?", (pid, parent))}
    for index in range(2, len(names) + 2):
        suffix = f" ({index}){dot}{extension}"
        candidate = stem[:NAME_MAX - len(suffix)] + suffix
        if candidate.casefold() not in names:
            return candidate


def preserve_member_files(uid):
    """Сохранить файлы соавторов до удаления проектов и родительских папок."""
    shared = state.DB.execute(
        "SELECT f.* FROM chat_project_files f JOIN chat_projects p ON p.id=f.project_id"
        " JOIN media m ON m.id=f.media_id AND m.user_id=f.user_id"
        " WHERE p.user_id=? AND p.inbox=0 AND f.user_id!=? ORDER BY f.created,f.id", (uid, uid)).fetchall()
    for file in shared:
        pid = chat_projects.inbox(file["user_id"])
        name = _available_name(pid, None, file["name"])
        state.DB.execute("UPDATE chat_project_files SET project_id=?,parent_id=NULL,name=?,name_key=? WHERE id=?",
                         (pid, name, name.casefold(), file["id"]))
        _touch_folder(pid, None, clock.NOW())
    rows = state.DB.execute(
        "SELECT id, project_id, parent_id, user_id, name FROM chat_project_files"
        " WHERE project_id IN (SELECT DISTINCT f.project_id FROM chat_project_files f"
        " JOIN chat_projects p ON p.id = f.project_id WHERE f.user_id = ? AND (p.user_id != ? OR p.inbox = 1))"
        " ORDER BY name_key, id", (uid, uid)).fetchall()
    by_id = {row["id"]: row for row in rows}
    now = clock.NOW()
    for row in rows:
        parent = by_id.get(row["parent_id"])
        if row["user_id"] == uid or parent is None or parent["user_id"] != uid:
            continue
        while parent is not None and parent["user_id"] == uid:
            parent = by_id.get(parent["parent_id"])
        pid, target = row["project_id"], parent["id"] if parent is not None else None
        name = _available_name(pid, target, row["name"])
        state.DB.execute("UPDATE chat_project_files SET parent_id = ?, name = ?, name_key = ? WHERE id = ?",
                         (target, name, name.casefold(), row["id"]))
        _touch_folder(pid, target, now)


def _results_folder_id(pid: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"studio:chat-results:{pid}").hex


def save_chat_results(uid, chat_id, files, *, server_id=None):
    """Keep local chat results in a project folder and return their stored names in input order."""
    row = state.DB.execute("SELECT project_id, protected_used FROM chats"
                           " WHERE id=? AND user_id=? AND deleted IS NULL", (chat_id, uid)).fetchone()
    if row is None or row["project_id"] is None:
        raise _error(404, "gone", "проект диалога не найден")
    if row["protected_used"]:
        raise _error(409, "protected", my_files.PROTECTED)
    pid = row["project_id"]
    chat_projects.access(uid, pid, write=True)
    folder_id = _results_folder_id(pid)
    now = clock.NOW()
    if not state.DB.execute("SELECT 1 FROM chat_project_files WHERE id=? AND project_id=? AND media_id IS NULL",
                            (folder_id, pid)).fetchone():
        _add(folder_id, uid, pid, None, _available_name(pid, None, RESULTS_FOLDER), now)
    names = []
    for name, mid in files:
        existing = state.DB.execute("SELECT id,name FROM chat_project_files WHERE project_id=? AND parent_id=? AND media_id=?",
                                    (pid, folder_id, mid)).fetchone()
        if existing is None:
            name = _available_name(pid, folder_id, name)
            file_id = uuid.uuid4().hex
            _add(file_id, uid, pid, folder_id, name, now, mid, "chat", now)
        else:
            file_id, name = existing
        if server_id is not None:
            state.DB.execute("INSERT OR IGNORE INTO chat_project_mcp_sources(file_id,server_id) VALUES(?,?)",
                             (file_id, server_id))
        names.append(name)
    return names


def ready_attachment_count(uid, chat_id, message_id):
    operations.check(uid)
    row = state.DB.execute(
        "SELECT c.protected_used, (SELECT count(*) FROM attachments WHERE message_id = msg.id AND kind = 'document')"
        " FROM chats c JOIN messages msg ON msg.chat_id = c.id WHERE c.id = ? AND c.user_id = ? AND c.deleted IS NULL"
        " AND msg.id = ? AND msg.status = 'streaming' AND msg.role = 'assistant'", (chat_id, uid, message_id)).fetchone()
    if row is None:
        raise _error(409, "state", "ответ уже завершён")
    if row[0]:
        raise _error(409, "protected", my_files.PROTECTED)
    return row[1]


async def store_attachments(uid, chat_id, message_id, rendered, *, limit, finalize=None):
    """Publish the files and attachment rows together, optionally in the same commit as the finished answer."""
    saved = []
    try:
        for name, mime, data in rendered:
            saved.append((name, await media.save_async(uid, data, mime, name)))
        if ready_attachment_count(uid, chat_id, message_id) + len(saved) > limit:
            raise _error(409, "limit", "Достигнут предел файлов для одного ответа.")
        state.DB.execute("BEGIN")
        try:
            names = save_chat_results(uid, chat_id, saved)
            now = clock.NOW()
            attachments = [(name, mid) for name, (_, mid) in zip(names, saved, strict=True)]
            state.DB.executemany("UPDATE media SET download_name = ? WHERE id = ? AND user_id = ?",
                                 [(name, mid, uid) for name, mid in attachments])
            state.DB.executemany("INSERT INTO attachments(id,user_id,message_id,kind,name,media_id,chars,created,artifact_name)"
                                 " VALUES (?,?,?,'document',?,?,0,?,?)",
                                 [(uuid.uuid4().hex, uid, message_id, name, mid, now, original)
                                  for (name, mid), (original, _) in zip(attachments, saved, strict=True)])
            if finalize is not None and not finalize():
                raise _error(409, "state", "ответ уже завершён")
            state.DB.execute("COMMIT")
        except BaseException:
            state.DB.execute("ROLLBACK")
            raise
    except BaseException:
        for _, mid in saved:
            await media.delete_async(uid, mid)
        raise
    return names


def _children(pid, parent):
    return state.DB.execute(
        "SELECT f.*, m.size, m.mime, m.rel_path FROM chat_project_files f LEFT JOIN media m ON m.id = f.media_id"
        " AND m.user_id = f.user_id WHERE f.project_id = ? AND f.parent_id IS ?"
        " AND (f.expires_at IS NULL OR f.expires_at>?)"
        " ORDER BY f.media_id IS NOT NULL, f.name_key, f.id", (pid, parent, clock.NOW())).fetchall()


ATTACHED_MEDIA = protected_policy.ATTACHED_MEDIA
PROTECTED_MEDIA = protected_policy.PROTECTED_MEDIA


def _chat_files(uid, pid, *, after="", mid="", limit=PAGE, sort: my_files.FileSort = "created",
                direction: my_files.SortDirection = "desc", public_only=False):
    key, order, later = my_files.media_file_order(sort, direction)
    return state.DB.execute(
        "WITH attached AS NOT MATERIALIZED (" + ATTACHED_MEDIA + "), protected AS NOT MATERIALIZED ("
        + PROTECTED_MEDIA + "), visible AS ("
        " SELECT media.*, MAX(a.protected_used) AS protected FROM attached a JOIN media"
        " ON media.id = a.media_id AND media.user_id = a.user_id WHERE a.project_id = :pid AND a.deleted IS NULL"
        " AND ((NOT :public_only AND a.user_id = :uid) OR NOT EXISTS (SELECT 1 FROM protected hidden"
        " WHERE hidden.media_id = a.media_id AND hidden.user_id = a.user_id))"
        " AND (:mid != '' OR a.protected_used OR NOT EXISTS (SELECT 1 FROM chat_project_files f"
        " WHERE f.project_id = :pid AND f.media_id = a.media_id AND f.user_id = a.user_id AND f.source_section = 'chat'))"
        " GROUP BY media.id) SELECT * FROM visible m"
        f" WHERE (:mid = '' OR m.id = :mid) AND (:after = '' OR ({key}, m.id) {later}"
        f" (SELECT {key}, m.id FROM visible m WHERE m.id = :after)) ORDER BY {order} LIMIT :limit",
        {"uid": uid, "pid": pid, "after": after, "mid": mid, "limit": limit, "public_only": public_only}).fetchall()


def _visible(uid, mid):
    closed = lock_policy.RESTRICTED.get() if lock_policy.RESTRICTED_UID.get() in (None, uid) else ()
    return not closed or not (lock_policy.media_sections(uid, mid) & closed)


protected_media = protected_policy.media_is_protected


def _readable(uid, author, mid):
    return _visible(uid, mid) if uid == author else not protected_media(author, mid)


def member_preview(uid, pid):
    entries = []
    children = {}
    rows = state.DB.execute(
        "WITH project_files AS MATERIALIZED (SELECT * FROM chat_project_files WHERE project_id = :pid),"
        " protected AS MATERIALIZED (SELECT DISTINCT user_id, media_id FROM (" + PROTECTED_MEDIA + ")"
        " WHERE user_id IN (SELECT user_id FROM project_files))"
        " SELECT f.parent_id, f.id, f.name, f.media_id, f.user_id FROM chat_project_files f"
        " LEFT JOIN media m ON m.id = f.media_id AND m.user_id = f.user_id"
        " LEFT JOIN protected p ON p.user_id = f.user_id AND p.media_id = f.media_id"
        " WHERE f.project_id = :pid AND (f.media_id IS NULL OR (m.id IS NOT NULL AND p.media_id IS NULL))"
        " AND (f.expires_at IS NULL OR f.expires_at>:now)"
        " ORDER BY f.media_id IS NOT NULL, f.name_key, f.id", {"pid": pid, "now": clock.NOW()})
    assets = set()
    for row in rows:
        children.setdefault(row["parent_id"], []).append(row)
        if row["media_id"] is not None:
            assets.add((row["user_id"], row["media_id"]))
    chat_files = _chat_files(uid, pid, limit=-1, public_only=True)
    assets.update((row["user_id"], row["id"]) for row in chat_files)
    hidden = lock_policy.restricted_media(assets)

    def visit(parent=None, prefix=""):
        for row in children.get(parent, ()):
            name, mid = prefix + row["name"], row["media_id"]
            if mid is None:
                entries.append({"path": name + "/", "dir": True})
                visit(row["id"], name + "/")
            elif (row["user_id"], mid) not in hidden:
                entries.append({"path": name, "dir": False})

    visit()
    entries.extend({"path": _source_name(row["download_name"]), "dir": False, "from_chat": True}
                   for row in chat_files if (row["user_id"], row["id"]) not in hidden)
    return entries

def _folder_totals(uid, pid, parent, children):
    totals = {row["id"]: {"size": 0, "files": 0, "folders": 0} for row in children if row["media_id"] is None}
    if not totals:
        return totals
    rows = state.DB.execute(
        "WITH RECURSIVE tree(folder, id, user_id, media_id) AS ("
        " SELECT id, id, user_id, media_id FROM chat_project_files"
        " WHERE project_id = :pid AND parent_id IS :parent AND media_id IS NULL"
        " UNION ALL SELECT tree.folder, f.id, f.user_id, f.media_id FROM tree JOIN chat_project_files f"
        " ON f.parent_id = tree.id AND f.project_id = :pid WHERE tree.media_id IS NULL"
        " AND (f.expires_at IS NULL OR f.expires_at > :now))"
        " SELECT tree.folder, tree.user_id, tree.media_id, m.size FROM tree"
        " LEFT JOIN media m ON m.id = tree.media_id AND m.user_id = tree.user_id WHERE tree.id != tree.folder",
        {"pid": pid, "parent": parent, "now": clock.NOW()}).fetchall()
    hidden = lock_policy.restricted_media({(r["user_id"], r["media_id"]) for r in rows if r["media_id"]})
    if any(r["media_id"] and r["user_id"] != uid for r in rows):
        hidden.update((r["user_id"], r["media_id"]) for r in state.DB.execute(
            "SELECT DISTINCT user_id, media_id FROM (" + PROTECTED_MEDIA + ")"
            " WHERE (user_id, media_id) IN (SELECT user_id, media_id FROM chat_project_files WHERE project_id = ? AND user_id <> ?)",
            (pid, uid)))
    for row in rows:
        total = totals.get(row["folder"])
        if total is None:
            continue
        mid = row["media_id"]
        if mid is None:
            total["folders"] += 1
        elif row["size"] is not None and (row["user_id"], mid) not in hidden:
            total["files"] += 1
            total["size"] += row["size"]
    return totals


def _file(pid, item_id, name, size, mime, *, created, mtime=None, from_chat=False):
    kind = _preview_kind(name, mime)
    source = f"/api/chat-projects/{pid}/files/content/{item_id}"
    preview = f"/api/chat-projects/{pid}/files/preview/{item_id}" if kind in ("pdf", "text", "html", "svg", "office") else source
    return {"id": item_id, "name": name, "dir": False, "size": size, "from_chat": from_chat,
            "created": created, "mtime": mtime,
            "download": source + "?download=1", "preview": {"url": preview, "kind": kind} if kind else None}


def _preview_kind(name, mime):
    suffix = name.lower().rpartition(".")[2] if "." in name else ""
    if "." + suffix in office_preview.EXTENSIONS:
        return "office"
    if suffix in ("markdown", "mdown"):
        return "text"
    return my_files.stored_preview_kind(name, mime)


def _tree_path(pid, row):
    path, labels = [], []
    while row is not None:
        path.append(row["id"])
        labels.append(row["name"])
        row = _entry(pid, row["parent_id"]) if row["parent_id"] else None
    return {"path": "/".join(reversed(path)), "label": "/".join(reversed(labels))}


@router.get("/locate/{mid}")
async def locate(pid: str, mid: str, request: Request):
    uid = request.state.user.id
    chat_projects.access(uid, pid)
    for row in state.DB.execute("SELECT id, name, parent_id, user_id FROM chat_project_files"
                                " WHERE project_id = ? AND media_id = ? AND (expires_at IS NULL OR expires_at>?)"
                                " ORDER BY created, id", (pid, mid, clock.NOW())):
        if _readable(uid, row["user_id"], mid):
            return _tree_path(pid, row)
    rows = _chat_files(uid, pid, mid=mid, limit=1) if _ID.fullmatch(mid) else []
    if rows and _visible(rows[0]["user_id"], mid):
        return {"path": f"{CHAT_FILES}/chat-{mid}", "label": rows[0]["download_name"]}
    raise _error(404, "gone", "файл или папка не найдены")


PENDING_INDEX = (
    "SELECT f.seq, f.id, f.name, f.media_id, f.user_id FROM chat_project_files f"
    " JOIN chat_projects p ON p.id = f.project_id"
    " JOIN media m ON m.id = f.media_id AND m.user_id = f.user_id"
    " LEFT JOIN project_file_fts idx ON idx.rowid = f.seq"
    " JOIN users author ON author.id = f.user_id AND author.disabled = 0"
    " JOIN users owner ON owner.id = p.user_id AND owner.disabled = 0"
    " WHERE p.file_search = 1 AND idx.rowid IS NULL AND m.size BETWEEN 1 AND ?"
    " AND NOT EXISTS (SELECT 1 FROM project_index_failures bad WHERE bad.file_id=f.id AND bad.media_id=f.media_id)"
)


def _pending_index(pid=None, *, after=0):
    if pid is None:
        return state.DB.execute(PENDING_INDEX + " AND f.seq > ? ORDER BY f.seq LIMIT 1",
                                (documents.DOC_MAX, after)).fetchone()
    return state.DB.execute(PENDING_INDEX + " AND p.id = ? LIMIT 1", (documents.DOC_MAX, pid)).fetchone()


def _read_index_input(path):
    with path.open("rb") as stream:
        return stream.read(documents.DOC_MAX + 1)


async def _index_file(row):
    name = row["name"]
    suffix = PurePosixPath(name.lower()).suffix
    if suffix not in (*documents.SUFFIXES, *office_preview.EXTENSIONS) or protected_media(row["user_id"], row["media_id"]):
        return ""
    try:
        data = await asyncio.to_thread(_read_index_input, media.path(row["user_id"], row["media_id"]))
        if not data or len(data) > documents.DOC_MAX:
            return ""
        if suffix not in documents.SUFFIXES:
            data, name = await office_preview.convert(data, suffix), "preview.pdf"
        return await asyncio.to_thread(documents.extract, name, data)
    except documents.DocumentError as error:
        if error.status == 429:
            raise
        if str(error) == documents.SCAN:
            return ""
        log.info("поиск проекта: файл не проиндексирован")
        return None
    except (OSError, HTTPException, office_preview.PreviewError):
        return None


async def _run_indexer():
    global INDEX_DIRTY
    while True:
        INDEX_DIRTY = False
        if await _index_pass():
            await clock.SLEEP(1)
        elif not INDEX_DIRTY:
            return


async def _index_pass() -> bool:
    """Вернуть True при временной занятости обработчиков. Файл остаётся в очереди."""
    after = 0
    while row := _pending_index(after=after):
        after = row["seq"]
        try:
            text = await _index_file(row)
        except documents.DocumentError:
            return True
        except Exception as exc:
            log.warning("поиск проекта: ошибка индексирования (%s)", type(exc).__name__)
            text = None
        current = state.DB.execute(PENDING_INDEX + " AND f.id = ? AND f.media_id = ? LIMIT 1",
                                   (documents.DOC_MAX, row["id"], row["media_id"])).fetchone()
        if current is not None:
            if text is None:
                state.DB.execute("INSERT OR REPLACE INTO project_index_failures(file_id,media_id,tried_at) VALUES (?,?,?)",
                                 (row["id"], row["media_id"], clock.NOW()))
                continue
            if text and protected_media(current["user_id"], current["media_id"]):
                text = ""
            state.DB.execute("INSERT INTO project_file_fts(rowid, text) VALUES (?, ?)", (current["seq"], text))
        await asyncio.sleep(0)
    return False


def index_project_files(pid=None):
    global INDEXER, INDEX_DIRTY
    if INDEXER is not None and not INDEXER.done():
        INDEX_DIRTY = True
        return
    project = (" AND id = ?", (pid,)) if pid is not None else ("", ())
    if state.DB.execute("SELECT 1 FROM chat_projects WHERE file_search" + project[0] + " LIMIT 1", project[1]).fetchone():
        INDEXER = asyncio.create_task(_run_indexer())


async def stop_indexer():
    global INDEXER
    if INDEXER is not None:
        INDEXER.cancel()
        await asyncio.gather(INDEXER, return_exceptions=True)
        INDEXER = None


@router.get("/index")
async def file_index(pid: str, request: Request):
    row = chat_projects.access(request.state.user.id, pid)
    return {"enabled": bool(row["file_search"])}


@router.put("/index")
async def set_file_index(pid: str, body: FileSearchIn, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    chat_projects.require(uid, pid)
    state.DB.execute("BEGIN")
    try:
        state.DB.execute("UPDATE chat_projects SET file_search = ? WHERE id = ?", (body.enabled, pid))
        if not body.enabled:
            state.DB.execute("DELETE FROM project_index_failures WHERE file_id IN ("
                             "SELECT id FROM chat_project_files WHERE project_id = ?)", (pid,))
            state.DB.execute("DELETE FROM project_file_fts WHERE rowid IN ("
                             "SELECT seq FROM chat_project_files WHERE project_id = ?)", (pid,))
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    if body.enabled:
        index_project_files(pid)
    return {"enabled": body.enabled}


@router.post("/search")
async def search(pid: str, body: SearchIn, request: Request):
    uid = request.state.user.id
    project = chat_projects.access(uid, pid)
    query = unicodedata.normalize("NFC", body.query.strip()).casefold()
    if not query:
        return {"items": [], "more": False, "complete": True}
    items, matches = [], {}
    if project["file_search"] and (match := knowledge._match(query)):
        for row in state.DB.execute(
                "SELECT f.*, snippet(project_file_fts, 0, '', '', ' … ', 28) AS excerpt"
                " FROM project_file_fts JOIN chat_project_files f ON f.seq = project_file_fts.rowid"
                " WHERE f.project_id = ? AND project_file_fts MATCH ? AND (f.expires_at IS NULL OR f.expires_at>?)"
                " ORDER BY rank, f.id", (pid, match, clock.NOW())):
            if _visible(row["user_id"], row["media_id"]) and not protected_media(row["user_id"], row["media_id"]):
                matches[row["id"]] = row
            if len(matches) > PAGE:
                break
    items.extend(_tree_path(pid, row) | {"text": row["excerpt"]} for row in matches.values())
    for row in state.DB.execute("SELECT * FROM chat_project_files WHERE project_id = ? AND media_id IS NOT NULL"
                                " AND instr(name_key, ?) > 0 AND (expires_at IS NULL OR expires_at>?)"
                                " ORDER BY name_key, id", (pid, query, clock.NOW())):
        if row["id"] not in matches and _readable(uid, row["user_id"], row["media_id"]):
            items.append(_tree_path(pid, row))
        if len(items) > PAGE:
            break
    if len(items) <= PAGE:
        for row in _chat_files(uid, pid, limit=-1, sort="name", direction="asc"):
            if query in row["download_name"].casefold() and _visible(row["user_id"], row["id"]):
                items.append({"path": f"{CHAT_FILES}/chat-{row['id']}", "label": row["download_name"]})
            if len(items) > PAGE:
                break
    counters = dict(pending=0, failed=0, unsupported=0, empty=0)
    if project["file_search"]:
        for row in state.DB.execute(
                "SELECT f.id,f.name,f.media_id,m.size,idx.rowid,idx.text='',bad.file_id,f.user_id FROM chat_project_files f"
                " LEFT JOIN project_index_failures bad ON bad.file_id=f.id AND bad.media_id=f.media_id"
                " JOIN media m ON m.id=f.media_id AND m.user_id=f.user_id"
                " LEFT JOIN project_file_fts idx ON idx.rowid=f.seq WHERE f.project_id=?"
                " AND (f.expires_at IS NULL OR f.expires_at>?)", (pid, clock.NOW())):
            if not _readable(uid, row["user_id"], row["media_id"]) or protected_media(row["user_id"], row["media_id"]):
                continue
            if row[3] > documents.DOC_MAX or PurePosixPath(row[1].lower()).suffix not in (
                    *documents.SUFFIXES, *office_preview.EXTENSIONS):
                counters["unsupported"] += 1
            elif row[4] is None and row[3]:
                counters["failed" if row[6] else "pending"] += 1
            elif row[5] or not row[3]:
                counters["empty"] += 1
    if counters["pending"]:
        index_project_files(pid)
    return {"items": items[:PAGE], "more": len(items) > PAGE, "complete": not (counters["pending"] or counters["failed"]),
            **({"index": counters} if any(counters.values()) else {})}


@router.get("", response_model=dict[str, Any])
async def list_files(pid: str, request: Request, parent: str | None = None, after: str = "",
                     sort: my_files.FileSort = "created", direction: my_files.SortDirection = "desc"):
    uid = request.state.user.id
    chat_projects.access(uid, pid)
    expire_files(pid)
    if parent == CHAT_FILES:
        rows = _chat_files(uid, pid, after=after, limit=PAGE + 1, sort=sort, direction=direction)
        entries = [_file(pid, f"chat-{r['id']}", r["download_name"], r["size"], r["mime"], created=r["created"], from_chat=True)
                   for r in rows[:PAGE] if _visible(r["user_id"], r["id"])]
        return {"entries": entries, "next": rows[PAGE - 1]["id"] if len(rows) > PAGE else None}
    _folder(pid, parent)
    children = _children(pid, parent)
    totals = _folder_totals(uid, pid, parent, children)
    results_folder = _results_folder_id(pid)
    entries = []
    for row in children:
        mid = row["media_id"]
        if mid is None:
            entries.append({"id": row["id"], "name": row["name"], "dir": True,
                            "created": row["created"], "mtime": row["mtime"], **totals[row["id"]]})
            if row["id"] == results_folder:
                entries[-1]["chat_results"] = True
        elif _readable(uid, row["user_id"], mid):
            entries.append(_file(pid, row["id"], row["name"], row["size"], row["mime"], created=row["created"], mtime=row["mtime"]))
            if row["expires_at"]:
                entries[-1].update(expires_at=row["expires_at"], ttl_days=row["ttl_days"])
    if parent is None:
        chat_files = [row for row in _chat_files(uid, pid, limit=-1) if _visible(row["user_id"], row["id"])]
        if chat_files:
            entries.insert(0, {"id": CHAT_FILES, "dir": True, "from_chat": True,
                               "size": sum(row["size"] for row in chat_files), "files": len(chat_files), "folders": 0})
    return {"entries": entries, "next": None}


@router.post("/folders", status_code=201)
async def mkdir(pid: str, body: FolderIn, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    chat_projects.access(uid, pid, write=True)
    _folder(pid, body.parent, mkdir=True)
    name = _name(body.name)
    if body.reuse:
        row = state.DB.execute("SELECT id FROM chat_project_files WHERE project_id = ? AND parent_id IS ?"
                               " AND name_key = ? AND media_id IS NULL", (pid, body.parent, name.casefold())).fetchone()
        if row is not None:
            return {"id": row["id"]}
    return _insert(uid, pid, body.parent, name)


@router.post("/import-preview")
async def import_preview(pid: str, body: ImportPreview, request: Request):
    uid = request.state.user.id
    chat_projects.access(uid, pid, write=True)
    depth = _folder(pid, body.parent)
    children = {}
    planned = {}
    results = []
    for file in body.files:
        try:
            parts = [_name(part).casefold() for part in file.path.split("/")]
        except HTTPException:
            results.append("invalid")
            continue
        if depth + len(parts) - 1 > DEPTH_MAX:
            results.append("invalid")
            continue
        if file.size > UPLOAD_MAX:
            results.append("too_large")
            continue
        parent = body.parent
        existing = True
        issue = None
        for index, name in enumerate(parts):
            final = index == len(parts) - 1
            key = tuple(parts[:index + 1])
            if existing and parent not in children:
                children[parent] = {row["name_key"]: row for row in _children(pid, parent)}
            row = children[parent].get(name) if existing else None
            if row is not None and (final or row["media_id"] is not None):
                issue = "exists"
                break
            if key in planned and (final or planned[key]):
                issue = "exists"
                break
            existing = row is not None
            parent = row["id"] if existing else None
        if issue is None:
            for index in range(len(parts)):
                planned[tuple(parts[:index + 1])] = index == len(parts) - 1
        results.append(issue)
    return {"issues": results}


BLOCK = 1 << 20
PARTIAL = {}


def discard_partial(uid, item):
    if PARTIAL.get(uid) is item:
        del PARTIAL[uid]
        item["timer"].cancel()
        if not item["busy"]:
            item["file"].close()


def stop_uploads(uid):
    if item := PARTIAL.get(uid):
        discard_partial(uid, item)


async def receive_block(uid, pid, parent, name, request):
    root = request.headers.get("x-studio-upload-checksum", "")
    match = re.fullmatch(r"bytes ([0-9]{1,10})-([0-9]{1,10})/([0-9]{1,10})", request.headers.get("content-range", ""))
    if not match or not re.fullmatch("[0-9a-f]{64}", root):
        raise _error(422, "upload", "Проверьте диапазон и контрольную сумму файла")
    start, end, size = map(int, match.groups())
    if not (0 <= start <= end < size <= UPLOAD_MAX and start % BLOCK == 0 and end == min(start+BLOCK, size)-1):
        raise _error(422, "upload", "Проверьте диапазон и контрольную сумму файла")
    raw = await forms.read_body(request, BLOCK)
    if len(raw) != end-start+1:
        raise _error(422, "upload", "Проверьте диапазон и контрольную сумму файла")
    operations.check(uid)
    chat_projects.access(uid, pid, write=True)
    _folder(pid, parent)
    key = pid, parent, name, size, root
    item = PARTIAL.get(uid)
    if item and item["busy"]:
        raise _error(409, "upload", "Дождитесь окончания записи файла")
    if not item or item["key"] != key:
        reserved = sum(v["key"][3] for owner, v in PARTIAL.items() if owner != uid)
        if start or (not item and len(PARTIAL) >= 64) or reserved + size > 4*UPLOAD_MAX:
            raise _error(409, "upload", "Повторите загрузку файла")
        stop_uploads(uid)
        item = PARTIAL[uid] = {"key": key, "file": tempfile.TemporaryFile(dir=state.CFG.tmp_dir), "offset": 0,
                               "busy": False, "hashes": [], "timer": None}
    if item["timer"]:
        item["timer"].cancel()
    item["timer"] = asyncio.get_running_loop().call_later(1800, discard_partial, uid, item)
    if start > item["offset"]:
        raise _error(409, "upload", "Повторите загрузку файла")
    block_hash = hashlib.sha256(raw).digest()
    if start < item["offset"]:
        if item["hashes"][start//BLOCK] != block_hash:
            raise _error(409, "upload", "Проверьте диапазон и контрольную сумму файла")
    else:
        def write():
            item["file"].seek(start)
            if item["file"].write(raw) != len(raw):
                raise OSError()
        item["busy"] = True
        try:
            from async_file import file_io
            await file_io(write)
        finally:
            item["busy"] = False
            if PARTIAL.get(uid) is not item:
                item["file"].close()
        auth.recheck(request)
        if PARTIAL.get(uid) is not item:
            raise _error(409, "upload", "Повторите загрузку файла")
        item["hashes"].append(block_hash)
        item["offset"] = end+1
    if item["offset"] == size:
        if hashlib.sha256(b"".join(item["hashes"])).hexdigest() != root:
            discard_partial(uid, item)
            raise _error(409, "upload", "Проверьте диапазон и контрольную сумму файла")
        item["busy"] = True
    return item


async def staged_blocks(item):
    from async_file import file_io
    stream = item["file"]
    await file_io(stream.seek, 0)
    for digest in item["hashes"]:
        block = await file_io(stream.read, BLOCK)
        if hashlib.sha256(block).digest() != digest:
            raise _error(409, "upload", "Проверьте диапазон и контрольную сумму файла")
        yield block


@router.post("/upload", status_code=201)
async def upload(pid: str, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    chat_projects.access(uid, pid, write=True)
    parent = request.headers.get("x-studio-folder") or None
    _folder(pid, parent)
    try:
        name = _name(unquote(request.headers.get("x-studio-name", ""), errors="strict"))
    except UnicodeError:
        raise _error(422, "invalid", "недопустимое имя файла") from None
    length = request.headers.get("content-length", "")
    if length.isascii() and length.isdecimal() and (len(length) > 10 or int(length) > UPLOAD_MAX):
        raise _error(413, "too_large", "файл больше 1 ГиБ")
    kind = my_files.preview_kind(name)
    mime = kind if kind in my_files.PREVIEW_MEDIA.values() else "application/octet-stream"
    raw_mtime = request.headers.get("x-studio-mtime", "")
    mtime = my_files.file_timestamp(int(raw_mtime) / 1000) if _MILLISECONDS.fullmatch(raw_mtime) else None
    staged = None
    try:
        if "content-range" in request.headers or "x-studio-upload-checksum" in request.headers:
            staged = await receive_block(uid, pid, parent, name, request)
            if not staged["busy"]:
                return {"size": staged["offset"], "done": False}
        mid = await media.save_stream(uid, staged_blocks(staged) if staged else request.stream(), mime, name, UPLOAD_MAX)
    except media.TooBig:
        raise _error(413, "too_large", "файл больше 1 ГиБ") from None
    except (OSError, media.StorageError):
        raise HTTPException(503, forms.STORAGE) from None
    finally:
        if staged and staged["busy"]:
            staged["busy"] = False
            discard_partial(uid, staged)
            staged["file"].close()
    try:
        auth.recheck(request)
        operations.check(uid)
        chat_projects.access(uid, pid, write=True)
        _folder(pid, parent)
        result = _insert(uid, pid, parent, name, mid, mtime=mtime)
        return {**result, "done": True, "size": staged["offset"]} if staged else result
    except BaseException:
        await media.delete_async(uid, mid)
        raise


@router.post("/from-section", status_code=201)
async def add_from_section(pid: str, body: SourceIn, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    chat_projects.access(uid, pid, write=True)
    _folder(pid, body.parent)
    if body.section not in my_files.STUDIO_SECTIONS:
        raise _error(422, "invalid", "неизвестный раздел")
    lock_policy.require_media(uid, body.media_id)
    rows = my_files.studio_files(uid, section=body.section, mid=body.media_id, limit=1)
    if not rows:
        raise _error(404, "gone", "файл не найден")
    if rows[0]["protected"] or protected_media(uid, body.media_id):
        raise _error(409, "protected", my_files.PROTECTED)
    return _insert(uid, pid, body.parent, _source_name(rows[0]["download_name"]), body.media_id, body.section,
                   mtime=rows[0]["created"])


def _require_deletable(uid, row):
    mid = row["media_id"]
    if mid and not _readable(uid, row["user_id"], mid):
        lock_policy.require_media(row["user_id"], mid)
        raise _error(404, "gone", "файл не найден")


def _selection(pid, ids):
    if not 0 < len(ids) <= SELECTION_MAX or not all(_ID.fullmatch(item_id) for item_id in ids):
        raise _error(422, "invalid", "неверный список файлов проекта")
    rows = [_entry(pid, item_id) for item_id in dict.fromkeys(ids)]
    if len({row["parent_id"] for row in rows}) != 1:
        raise _error(422, "invalid", "выберите файлы и папки на одном уровне")
    return rows


class Retention(BaseModel):
    days: int = Field(0, ge=0, le=3650, strict=True)
    permanent_copy: StrictBool = False


@router.post("/{item_id}/retention")
async def retention(pid: str, item_id: str, body: Retention, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    chat_projects.require(uid, pid)
    row = _entry(pid, item_id)
    mid = row["media_id"]
    if not mid or row["user_id"] != uid or protected_media(uid, mid) or not _visible(uid, mid):
        raise _error(404, "gone", "файл не найден")
    if body.permanent_copy:
        title = _available_name(pid, row["parent_id"], row["name"])
        copy_id = uuid.uuid4().hex
        with state.transaction():
            _add(copy_id, uid, pid, row["parent_id"], title, clock.NOW(), mid, row["source_section"], row["mtime"])
            state.DB.execute("INSERT INTO chat_project_mcp_sources(file_id,server_id)"
                             " SELECT ?,server_id FROM chat_project_mcp_sources WHERE file_id=?", (copy_id, item_id))
        return {"id": copy_id}
    until = clock.NOW() + body.days*86400 if body.days else None
    state.DB.execute("UPDATE chat_project_files SET ttl_days=?, expires_at=? WHERE id=?", (body.days or None, until, item_id))
    return {"id": item_id, "expires_at": until}


def expire_files(pid=None):
    if state.DB.in_transaction:
        return
    candidates = state.DB.execute(
        "SELECT f.* FROM chat_project_files f"
        " WHERE f.expires_at<=? AND f.media_id IS NOT NULL AND (? IS NULL OR f.project_id=?)"
        " ORDER BY f.expires_at LIMIT 256", (clock.NOW(), pid, pid)).fetchall()
    for row in candidates:
        if _visible(row["user_id"], row["media_id"]):
            _trash(row["user_id"], row["project_id"], [row])


def _trash(uid, pid, selected):
    ids = [row["id"] for row in selected]
    marks = ",".join("?" * len(ids))
    now = clock.NOW()
    state.DB.execute("BEGIN")
    try:
        rows = state.DB.execute(
            "WITH RECURSIVE tree(root, id, depth) AS ("
            f" SELECT id, id, 0 FROM chat_project_files WHERE project_id = ? AND id IN ({marks})"
            " UNION ALL SELECT tree.root, f.id, tree.depth + 1 FROM chat_project_files f JOIN tree ON f.parent_id = tree.id"
            " WHERE f.project_id = ?) SELECT tree.root, f.*, (SELECT json_group_array(server_id)"
            " FROM chat_project_mcp_sources WHERE file_id=f.id) AS sources"
            " FROM tree JOIN chat_project_files f ON f.id=tree.id ORDER BY depth", (pid, *ids, pid)).fetchall()
        for row in rows:
            _require_deletable(uid, row)
        # The results folder has a deterministic live id and may be deleted more than once.
        archived = {r["id"]: uuid.uuid4().hex for r in rows}
        state.DB.executemany(
            "INSERT INTO project_file_trash(id, root_id, deleted, actor, project_id, user_id, parent_id, name,"
            " created, mtime, media_id, source_section, sources, ttl_days) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ((archived[r["id"]], archived[r["root"]], now, uid, pid, r["user_id"],
              archived.get(r["parent_id"], r["parent_id"]), r["name"], r["created"],
              r["mtime"], r["media_id"], r["source_section"], r["sources"], r["ttl_days"]) for r in rows))
        state.DB.execute(f"DELETE FROM chat_project_files WHERE project_id = ? AND id IN ({marks})", (pid, *ids))
        _touch_folder(pid, selected[0]["parent_id"], now)
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise


def _deleted(uid, pid, root=None):
    import trash
    project = chat_projects.access(uid, pid, write=True)
    expire_files(pid)
    rows = state.DB.execute(
        "SELECT t.*, m.size FROM project_file_trash t LEFT JOIN media m ON m.id=t.media_id"
        " WHERE t.project_id=? AND (t.actor=? OR ?) AND t.deleted>=?"
        " AND (? IS NULL OR t.root_id=?) ORDER BY t.deleted DESC, t.rowid",
        (pid, uid, project["user_id"] == uid, clock.NOW() - trash.TRASH_SEC, root, root))
    groups = {}
    for row in rows:
        groups.setdefault(row["root_id"], []).append(row)
    for key, group in groups.items():
        if group[0]["id"] == key and all(not r["media_id"] or _readable(uid, r["user_id"], r["media_id"]) for r in group):
            yield group


@router.get("/trash")
async def deleted(pid: str, request: Request):
    return {"items": [{"id": group[0]["id"], "name": group[0]["name"], "deleted": group[0]["deleted"],
                       "files": sum(bool(r["media_id"]) for r in group), "bytes": sum(r["size"] or 0 for r in group)}
                      for group in _deleted(request.state.user.id, pid)]}


@router.post("/trash/{root}/restore")
async def restore(pid: str, root: str, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    group = next(_deleted(uid, pid, root), None)
    if not group:
        raise _error(404, "gone", "запись корзины не найдена")
    original = group[0]
    parent = original["parent_id"]
    if parent and not state.DB.execute("SELECT 1 FROM chat_project_files WHERE project_id=? AND id=?",
                                       (pid, parent)).fetchone():
        parent = None
    name = _available_name(pid, parent, original["name"])
    restored = {}
    state.DB.execute("BEGIN")
    try:
        for row in group:
            is_root = row["id"] == root
            dest = parent if is_root else restored.get(row["parent_id"])
            item_id = uuid.uuid4().hex
            restored[row["id"]] = item_id
            title = name if is_root else _available_name(pid, dest, row["name"])
            _add(item_id, row["user_id"], pid, dest, title, row["created"],
                 row["media_id"], row["source_section"], row["mtime"])
            if days := row["ttl_days"]:
                state.DB.execute("UPDATE chat_project_files SET ttl_days=?, expires_at=? WHERE id=?",
                                 (days, clock.NOW() + days*86400, item_id))
            state.DB.executemany("INSERT OR IGNORE INTO chat_project_mcp_sources(file_id,server_id) VALUES (?,?)",
                                 ((item_id, sid) for sid in json.loads(row["sources"])))
        _touch_folder(pid, parent, clock.NOW())
        state.DB.execute("DELETE FROM project_file_trash WHERE project_id=? AND root_id=?", (pid, root))
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    return {"id": restored[root], "name": name, "parent": parent}


def purge_expired(edge):
    expire_files()
    state.DB.execute("BEGIN")
    try:
        rows = state.DB.execute("SELECT DISTINCT t.user_id, t.media_id, m.rel_path FROM project_file_trash t"
                                " JOIN media m ON m.id=t.media_id WHERE t.deleted < ?", (edge,)).fetchall()
        count = state.DB.execute("DELETE FROM project_file_trash WHERE deleted < ?", (edge,)).rowcount
        for author, mid, path in rows:
            if not media.referenced(author, mid):
                media.queue(author, [(mid, path)])
                state.DB.execute("DELETE FROM media WHERE user_id=? AND id=?", (author, mid))
        state.DB.execute("COMMIT")
        return count
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise


@router.post("/delete-selection", status_code=204)
async def remove_selection(pid: str, body: SelectionIn, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    chat_projects.access(uid, pid, write=True)
    _trash(uid, pid, _selection(pid, body.ids))


@router.delete("/{item_id}", status_code=204)
async def remove(pid: str, item_id: str, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    chat_projects.access(uid, pid, write=True)
    row = _entry(pid, item_id)
    _require_deletable(uid, row)
    mid = row["media_id"]
    if mid is None and state.DB.execute("SELECT 1 FROM chat_project_files WHERE parent_id = ? LIMIT 1",
                                        (item_id,)).fetchone():
        raise _error(409, "not_empty", "сначала удалите содержимое папки")
    _trash(uid, pid, [row])


def _asset(uid: int, pid: str, item_id: str):
    chat_projects.access(uid, pid)
    if item_id.startswith("chat-"):
        mid = item_id.removeprefix("chat-")
        rows = _chat_files(uid, pid, mid=mid, limit=1) if _ID.fullmatch(mid) else []
        if not rows:
            raise _error(404, "gone", "файл не найден")
        author, mid, name, mime = (rows[0][key] for key in ("user_id", "id", "download_name", "mime"))
    else:
        row = _entry(pid, item_id)
        author, mid, name, mime = (row[key] for key in ("user_id", "media_id", "name", "mime"))
    if mid is None:
        raise _error(404, "gone", "файл не найден")
    lock_policy.require_media(author, mid)
    if not _readable(uid, author, mid):
        raise _error(404, "gone", "файл не найден")
    return author, mid, name, mime


@router.get("/preview/{item_id}")
async def preview(pid: str, item_id: str, request: Request, page: int | None = Query(None, ge=1), source: bool = False):
    author, mid, name, mime = _asset(request.state.user.id, pid, item_id)
    if source:
        return await my_files.local_source(author, mid)
    kind = _preview_kind(name, mime)
    if kind in ("html", "svg") and protected_media(author, mid):
        raise _error(409, "protected", my_files.PROTECTED)
    return await my_files.local_preview(author, mid, name, kind=kind, page=page)


@router.post("/translation-source")
async def translation_source(pid: str, body: ProjectPath, request: Request):
    """Select an owned, unprotected file for the translation form without putting its path in the URL."""
    uid = request.state.user.id
    if "translate" in lock_policy.RESTRICTED.get():
        raise _error(423, "screen_locked", "студия заперта")
    chat_projects.access(uid, pid)
    parts = body.path.replace("\\", "/").split("/")
    if len(parts) > DEPTH_MAX+1:
        raise _error(404, "gone", "файл не найден")
    parent = None
    for index, name in enumerate(parts):
        row = state.DB.execute("SELECT id, media_id FROM chat_project_files WHERE project_id=? AND parent_id IS ?"
                               " AND name_key=? AND user_id=?", (pid, parent, _name(name).casefold(), uid)).fetchone()
        if not row or bool(row["media_id"]) != (index == len(parts)-1):
            raise _error(404, "gone", "файл не найден")
        parent = row["id"]
    _, mid, name, _ = _asset(uid, pid, parent)
    if protected_media(uid, mid):
        raise _error(409, "protected", my_files.PROTECTED)
    path = media.path(uid, mid)
    def read():
        with path.open("rb") as stream:
            return stream.read(documents.DOC_MAX+1)
    try:
        data = await asyncio.to_thread(read)
    except OSError:
        raise HTTPException(503, forms.STORAGE) from None
    auth.recheck(request)
    if "translate" in lock_policy.RESTRICTED.get():
        raise _error(423, "screen_locked", "студия заперта")
    if _asset(uid, pid, parent)[1] != mid or protected_media(uid, mid):
        raise _error(404, "gone", "файл не найден")
    if len(data) > documents.DOC_MAX:
        raise _error(413, "too_large", "файл больше 20 МиБ")
    return Response(data, media_type="application/octet-stream", headers={
        "Cache-Control": "no-store", "Content-Disposition": media.disposition(name)})


@router.get("/content/{item_id}")
async def content(pid: str, item_id: str, request: Request):
    author, mid, name, _ = _asset(request.state.user.id, pid, item_id)
    return await media.serve(author, mid, request, filename=name, cache="no-store")


def _archive_asset(assets, row, mid):
    author = row["user_id"]
    if protected_media(author, mid):
        raise _error(409, "protected", "в архиве есть файлы с защищённым источником")
    if row["rel_path"] is None:
        raise _error(409, "missing", "выбранный файл недоступен в хранилище")
    file = state.CFG.media_dir / row["rel_path"]
    assets[file] = (author, mid)
    return file


def _append_archive_rows(uid, pid, entries, assets, rows, prefix="", *, selected=False):
    for row in rows:
        name = prefix + row["name"]
        timestamp = row["created"] if row["mtime"] is None else row["mtime"]
        mid = row["media_id"]
        if mid is None:
            entries.append((name + "/", None, timestamp))
            _append_archive_rows(uid, pid, entries, assets, _children(pid, row["id"]), name + "/")
        else:
            lock_policy.require_media(row["user_id"], mid)
            if _readable(uid, row["user_id"], mid):
                entries.append((name, _archive_asset(assets, row, mid), timestamp))
            elif selected:
                raise _error(404, "gone", "файл или папка не найдены")


def _archive_entries(uid, pid, parent, assets):
    entries = []
    if parent != CHAT_FILES:
        _folder(pid, parent)
        _append_archive_rows(uid, pid, entries, assets, _children(pid, parent))
    if parent is None or parent == CHAT_FILES:
        rows = _chat_files(uid, pid, limit=-1)
        if any(row["protected"] for row in rows):
            raise _error(409, "protected", "в архиве есть файлы диалогов с защищённым источником")
        names = {name.split("/", 1)[0].casefold() for name, _, _ in entries}
        label = "Файлы диалогов"
        while label.casefold() in names:
            label += "_"
        prefix = label + "/" if parent is None else ""
        safe = [{"download_name": _source_name(row["download_name"])} for row in rows]
        for name, row in zip(media._entry_names(safe), rows):
            lock_policy.require_media(row["user_id"], row["id"])
            entries.append((prefix + name, _archive_asset(assets, row, row["id"]), row["created"]))
    return entries


@router.get("/zip")
async def download_zip(pid: str, request: Request, parent: str | None = None,
                       item: list[str] | None = Query(default=None), check: bool = False):
    uid = request.state.user.id
    project = chat_projects.access(uid, pid)
    assets = {}
    if item:
        entries = []
        if parent == CHAT_FILES:
            selection = list(dict.fromkeys(item))
            if len(selection) > SELECTION_MAX or any(not key.startswith("chat-") or not _ID.fullmatch(key[5:])
                                                     for key in selection):
                raise _error(422, "invalid", "неверный список файлов проекта")
            rows = {f"chat-{row['id']}": row for row in _chat_files(uid, pid, limit=-1)}
            if any(key not in rows or rows[key]["protected"] for key in selection):
                raise _error(404, "gone", "файл или папка не найдены")
            chosen = [rows[key] for key in selection]
            for name, row in zip(media._entry_names(chosen), chosen, strict=True):
                lock_policy.require_media(row["user_id"], row["id"])
                entries.append((name, _archive_asset(assets, row, row["id"]), row["created"]))
        else:
            _append_archive_rows(uid, pid, entries, assets, _selection(pid, item), selected=True)
        title = project["name"]
    else:
        entries = _archive_entries(uid, pid, parent, assets)
        title = _entry(pid, parent)["name"] if parent and parent != CHAT_FILES else project["name"]
    if assets:
        def check_files():
            for file in assets:
                if not file.is_file():
                    raise FileNotFoundError
                with file.open("rb") as stream:
                    stream.read(1)
        try:
            await asyncio.to_thread(check_files)
        except OSError:
            raise _error(409, "missing", "выбранный файл недоступен в хранилище") from None
    if check:
        query = urlencode([(key, value) for key, value in request.query_params.multi_items() if key != "check"])
        return {"url": request.url.path + ("?" + query if query else "")}

    async def stream():
        chunks = media._zip_chunks(entries, media.user_zone(uid), strict=True)
        try:
            async for file, block in iterate_in_threadpool(chunks):
                if not lock_policy.stream_live(request.state.digest, uid, {"chat"}):
                    raise media.StorageError("доступ к файлу архива изменился")
                chat_projects.access(uid, pid)
                if file is not None and (protected_media(*assets[file]) or
                        lock_policy.media_sections(*assets[file]) & lock_policy.hidden(request.state.digest)):
                    raise media.StorageError("доступ к файлу архива изменился")
                yield block
        finally:
            await asyncio.to_thread(chunks.close)

    return StreamingResponse(stream(), media_type="application/zip",
                             headers={"Content-Disposition": media.disposition(_source_name(title) + ".zip"),
                                      "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
