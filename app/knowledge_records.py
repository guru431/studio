"""Full documents, private deadline marks and evidence from visible knowledge bases."""
import asyncio
import base64
from datetime import date, datetime, timedelta
import json
import re
from typing import Any, Literal

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

import auth
import clock
import db
import knowledge
import operations
import media
import security
import state
import table_analysis
from studio_native import core

router = APIRouter(prefix="/api/knowledge")
SEARCH_SLOTS = asyncio.Semaphore(2)
MAX_MATCHES = 100_000
PASSWORD = re.compile(r"(?i)\b(пароль|password)([ \t]*[:=][ \t]*)([^\t\n\r]+)")
# Документ после индексации неизменяем. Сохраняем только ключи недавно показанных
# сроков. Доступ к документу проверяется заново даже при попадании в кэш.
_DEADLINES = {}


def _remember_deadline(doc_id, key):
    _DEADLINES[doc_id, key] = None
    if len(_DEADLINES) > 1024:
        del _DEADLINES[next(iter(_DEADLINES))]


def prepare(name, data, text):
    text, secrets = core.mask_columns(text) if name.lower().endswith(".xlsx") else (text, [])

    def store(value):
        secrets.append(value)
        return f"⟦•••• {len(secrets)}⟧"

    text = PASSWORD.sub(lambda m: m[1] + m[2] + store(m[3]), text)
    return (text, security.encrypt(base64.b64encode(data).decode("ascii")), security.encrypt(json.dumps(secrets)) if secrets else None)


def document(uid, doc_id):
    row = state.DB.execute("SELECT id, kb_id, name FROM kb_documents WHERE id=? AND deleted IS NULL AND kb_id IS NOT NULL",
                           (doc_id,)).fetchone()
    if not row or not knowledge.visible_ids(uid, [row["kb_id"]]):
        raise HTTPException(404, knowledge.DOC_GONE)
    return row


def contents(doc_id, conn=None):
    rows = (conn or state.DB).execute("SELECT n,text FROM kb_chunks WHERE doc_id=? ORDER BY n", (doc_id,))
    return core.join_chunks(rows, knowledge.OVERLAP)


@router.get("/documents/{doc_id}")
async def whole(doc_id: str, request: Request):
    doc = document(request.state.user.id, doc_id)
    row = state.DB.execute("SELECT secrets IS NULL FROM kb_originals WHERE doc_id=?", (doc_id,)).fetchone()
    return {"name": doc["name"], "text": contents(doc_id), "original": bool(row and row[0]), "masked": bool(row and not row[0])}


@router.get("/documents/{doc_id}/original")
async def original(doc_id: str, request: Request):
    uid = request.state.user.id
    doc, body = await read_original(uid, doc_id)
    auth.recheck(request)
    return Response(body, media_type="application/octet-stream", headers={
        "Content-Disposition": media.disposition(doc["name"]), "Cache-Control": "no-store"})


async def read_original(uid, doc_id):
    doc = document(uid, doc_id)
    row = state.DB.execute("SELECT original FROM kb_originals WHERE doc_id=? AND secrets IS NULL", (doc_id,)).fetchone()
    if not row:
        raise HTTPException(404, knowledge.DOC_GONE)
    try:
        body = await asyncio.to_thread(lambda: base64.b64decode(security.decrypt(row[0]), validate=True))
    except (InvalidToken, ValueError):
        raise HTTPException(404, knowledge.DOC_GONE) from None
    document(uid, doc_id)
    return doc, body


@router.post("/documents/{doc_id}/show/{number}")
async def reveal(doc_id: str, number: int, request: Request):
    document(request.state.user.id, doc_id)
    row = state.DB.execute("SELECT secrets FROM kb_originals WHERE doc_id=?", (doc_id,)).fetchone()
    if row and row[0] and number > 0:
        try:
            values = json.loads(security.decrypt(row[0]))
            if isinstance(values, list) and number <= len(values) and isinstance(values[number - 1], str):
                return {"value": values[number - 1], "seconds": 120}
        except (InvalidToken, ValueError, RecursionError):
            pass
    raise HTTPException(404, knowledge.DOC_GONE)


class ExcelQuery(BaseModel):
    sheet: int = Field(1, ge=1)
    header_row: int = Field(0, ge=0)
    page: int = Field(1, ge=1)
    filters: list[dict] = Field(default_factory=list, max_length=20)
    schema_only: bool = False
    checks_columns: str = Field("", max_length=7)
    assignee_column: int = Field(0, ge=0, le=16384)


@router.post("/documents/{doc_id}/excel", response_model=dict[str, Any])
async def excel(doc_id: str, body: ExcelQuery, request: Request):
    uid = request.state.user.id
    if not document(uid, doc_id)["name"].lower().endswith(".xlsx"):
        raise HTTPException(422, {"code": "format", "message": "выберите книгу XLSX"})
    # Use only the indexed, masked text. The encrypted original can contain private fields.
    async with SEARCH_SLOTS:
        auth.recheck(request)
        document(uid, doc_id)
        try:
            result = await asyncio.to_thread(table_analysis.indexed, contents(doc_id), body)
        except table_analysis.Error as e:
            raise HTTPException(422, {"code": "document", "message": str(e)}) from None
        except (ValueError, KeyError, TypeError):
            raise HTTPException(422, {"code": "format", "message": "проверьте условия отбора"}) from None
        auth.recheck(request)
        document(uid, doc_id)
        return result


class Lookup(BaseModel):
    mode: Literal["person", "connections", "meetings", "deadlines", "mentions"]
    query: str = Field("", max_length=120)
    source: str = Field("", max_length=120)
    kind: str = Field("", max_length=15)
    subject: str = Field("", max_length=120)
    who: str = Field("", max_length=120)
    days: int | None = Field(None, ge=0, le=3660)
    status: Literal["all", "open", "done", "overdue"] = "all"
    recent: bool = False
    limit: int = Field(100, ge=1, le=100)
    export: Literal["", "xlsx", "pdf"] = ""
    lang: Literal["ru", "en"] = "ru"
    shared: bool = False
    line_only: bool = False
    stable_order: bool = False
    start: date | None = None
    end: date | None = None
    offset: int = Field(0, ge=0, le=10_000)


class SearchOptions(BaseModel):
    kind: str = Field("", max_length=15)
    source: str = Field("", max_length=180)
    start: date | None = None
    end: date | None = None
    recent: bool = False
    limit: int = Field(knowledge.TOP_K, ge=1, le=30)
    document_id: str = Field("", max_length=64)
    part: int = Field(1, ge=1, le=100000)


async def filtered(task, args, scope, internal):
    opts = SearchOptions.model_validate(args)
    uid = task.user_id
    docs = knowledge._scope(uid, scope.get("kb_ids", ()), scope.get("attachment_ids", ()))
    zone = media.user_zone(uid)
    rows = state.DB.execute("SELECT id,created,(SELECT substr(text,1,500) FROM kb_chunks c"
                            " WHERE c.doc_id=d.id AND n=1) AS intro FROM kb_documents d"
                            " WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(list(docs)),))
    dates = core.knowledge_dates(rows, docs, opts, lambda created: datetime.fromtimestamp(created, zone).date())
    query = args["query"].strip()
    if opts.document_id:
        ident = opts.document_id
        if ident not in dates:
            raise ValueError()
        row = state.DB.execute("SELECT text FROM kb_chunks WHERE doc_id=? AND n=?", (ident, opts.part)).fetchone()
        hits = [knowledge.Hit(docs[ident], opts.part, row[0], 1, ident)] if row else []
    else:
        hits = await knowledge._search(uid, query, {i: docs[i] for i in dates},
                                       knowledge.CANDIDATES if opts.recent else opts.limit, task.knowledge_cache,
                                       internal=internal)
        if opts.recent:
            hits = sorted(hits, key=lambda h: dates[h.doc_id], reverse=True)[:opts.limit]
    current = knowledge._scope(uid, scope.get("kb_ids", ()), scope.get("attachment_ids", ()))
    hits = [h for h in hits if h.doc_id in current]
    view = knowledge.hits_view(hits)

    def marked_page(doc_id, n):
        return state.DB.execute("SELECT text FROM kb_chunks WHERE doc_id=? AND n<=? AND instr(text,'[стр. ')"
                                " ORDER BY n DESC LIMIT 1", (doc_id, n)).fetchone()

    return core.knowledge_result(query, hits, view, dates, marked_page, knowledge.NOTHING)


def records(doc, text, body):
    return core.lookup_rows(doc["name"], text, body, MAX_MATCHES)


@router.post("/records", response_model=dict[str, Any])
async def lookup(body: Lookup, request: Request):
    uid = request.state.user.id
    if body.mode == "mentions" and not body.query.strip():
        raise HTTPException(422, {"code": "name", "message": "укажите слово или фразу"})
    if body.mode in {"person", "connections"} and not body.query.strip():
        raise HTTPException(422, {"code": "name", "message": "укажите фамилию"})
    zone = media.user_zone(uid)
    today = datetime.fromtimestamp(clock.NOW(), zone).date()
    if body.mode == "deadlines" and body.days is not None and not body.start and not body.end:
        body.start = today - timedelta(days=30)
        body.end = today + timedelta(days=body.days)
    if body.start and body.end and body.start > body.end:
        raise HTTPException(422, {"code": "period", "message": "проверьте начало и конец периода"})
    bases = knowledge.bases(uid)
    for base in bases:
        for doc in base["documents"]:
            doc["uploaded"] = datetime.fromtimestamp(doc["created"], zone).date()
    reader = db.reader(state.DB)
    def search():
        with reader() as conn:
            return _lookup(conn, uid, bases, body, today.isoformat())
    if SEARCH_SLOTS.locked():
        raise HTTPException(429, {"code": "busy", "message": "Дождитесь завершения поиска по базе знаний"})
    async with SEARCH_SLOTS:
        from async_file import file_io
        result = await file_io(search)
        if body.export and body.mode in {"meetings", "deadlines"}:
            result = await _export(uid, body, result["items"])
    auth.recheck(request)
    ids = [base["id"] for base in bases]
    if ids != knowledge.visible_ids(uid, ids):
        raise HTTPException(409, {"code": "changed", "message": "Доступ к базе знаний изменился"})
    if isinstance(result, dict):
        if body.mode == "deadlines":
            for item in result["items"]:
                _remember_deadline(item["id"], item["key"])
        result["may_mark_shared"] = request.state.user.is_admin
    return result


async def _export(uid, body, items):
    import chat_exports
    import file_tools
    import office_tools

    if not items:
        raise HTTPException(422, {"code": "empty", "message": "нет строк для выгрузки"})
    rows = core.record_table(items, body.mode == "meetings", body.lang == "en")
    if body.export == "xlsx":
        raw = await asyncio.to_thread(office_tools.spreadsheet, rows)
    else:
        async with chat_exports.pdf_slot(uid):
            table = core.record_html(rows, chat_exports.LANDSCAPE)
            raw = await chat_exports.render_pdf_async(chat_exports._html_block(table))
    return file_tools.download(f"{body.mode}.{body.export}", raw)


def _lookup(conn, uid, bases, body, today):
    done = set()
    if body.mode == "deadlines":
        if body.shared:
            done.update(map(tuple, conn.execute("SELECT doc_id,substr(item,8) FROM kb_completed WHERE item LIKE 'shared:%'")))
        else:
            done.update(map(tuple, conn.execute("SELECT doc_id,item FROM kb_completed WHERE user_id=?", (uid,))))

    def read_text(doc_id, state):
        if state in ("ready", "done") or knowledge.complete_text(doc_id, conn):
            return contents(doc_id, conn)
        return None

    try:
        return core.record_page(bases, body, today, done, read_text, MAX_MATCHES)
    except OverflowError as exc:
        raise HTTPException(413, {"code": "too_large", "message": str(exc)}) from None


class Mark(BaseModel):
    shared: bool = False
    key: str = Field(pattern=r"^[a-f0-9]{64}$")
    done: bool


@router.put("/documents/{doc_id}/deadline")
async def mark(doc_id: str, body: Mark, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    doc = document(uid, doc_id)
    if (doc_id, body.key) not in _DEADLINES:
        reader = db.reader(state.DB)

        def verify():
            with reader() as conn:
                return any(row["key"] == body.key for row in records(doc, contents(doc_id, conn), Lookup(mode="deadlines")))

        async with SEARCH_SLOTS:
            from async_file import file_io
            found = await file_io(verify)
        auth.recheck(request)
        operations.check(uid)
        if not found or document(uid, doc_id)["kb_id"] != doc["kb_id"]:
            raise HTTPException(404, knowledge.DOC_GONE)
        _remember_deadline(doc_id, body.key)
    if body.shared:
        auth.require_admin(request)
        if not state.DB.execute("SELECT 1 FROM knowledge_bases WHERE id=? AND user_id IS NULL", (doc["kb_id"],)).fetchone():
            raise HTTPException(404, knowledge.DOC_GONE)
        key = "shared:" + body.key
        if body.done:
            state.DB.execute("INSERT OR IGNORE INTO kb_completed(user_id,doc_id,item) VALUES(?,?,?)", (uid, doc_id, key))
        else:
            state.DB.execute("DELETE FROM kb_completed WHERE doc_id=? AND item=?", (doc_id, key))
        return {"done": body.done}
    state.DB.execute("INSERT OR IGNORE INTO kb_completed(user_id,doc_id,item) VALUES (?,?,?)" if body.done else
                     "DELETE FROM kb_completed WHERE user_id=? AND doc_id=? AND item=?", (uid, doc_id, body.key))
    return {"done": body.done}
