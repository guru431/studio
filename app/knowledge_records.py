"""Full documents, private deadline marks and evidence from visible knowledge bases."""
import asyncio
from datetime import date, datetime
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
# Документ после индексации неизменяем. Сохраняем только ключи недавно показанных
# сроков. Доступ к документу проверяется заново даже при попадании в кэш.
_DEADLINES = {}


def prepare(name, data, text):
    return core.knowledge_prepare(name, data, text, security.encrypt)


def document(uid, doc_id):
    row = core.knowledge_visible_document(state.DB, uid, doc_id, knowledge.visible_ids)
    if row is None:
        raise HTTPException(404, knowledge.DOC_GONE)
    return row


def contents(doc_id, conn=None):
    return core.knowledge_read_text(conn or state.DB, doc_id, knowledge.OVERLAP)


@router.get("/documents/{doc_id}")
async def whole(doc_id: str, request: Request):
    doc = document(request.state.user.id, doc_id)
    return core.knowledge_read_full(state.DB, doc_id, doc["name"], knowledge.OVERLAP)


@router.get("/documents/{doc_id}/original")
async def original(doc_id: str, request: Request):
    uid = request.state.user.id
    doc, body = await read_original(uid, doc_id)
    auth.recheck(request)
    return Response(body, media_type="application/octet-stream", headers={
        "Content-Disposition": media.disposition(doc["name"]), "Cache-Control": "no-store"})


async def read_original(uid, doc_id):
    doc = document(uid, doc_id)
    row = core.knowledge_original(state.DB, doc_id)
    if not row:
        raise HTTPException(404, knowledge.DOC_GONE)
    try:
        body = await asyncio.to_thread(core.knowledge_decode_file, row, security.decrypt)
    except (InvalidToken, ValueError):
        raise HTTPException(404, knowledge.DOC_GONE) from None
    document(uid, doc_id)
    return doc, body


@router.post("/documents/{doc_id}/show/{number}")
async def reveal(doc_id: str, number: int, request: Request):
    document(request.state.user.id, doc_id)
    row = core.knowledge_masked_fields(state.DB, doc_id)
    try:
        if (value := core.knowledge_secret(row, number, security.decrypt)) is not None:
            return value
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
    dates, subset, limit, recent = core.content_selection(
        state.DB, docs, opts, lambda created: datetime.fromtimestamp(created, zone).date(), knowledge.CANDIDATES)
    query = args["query"].strip()
    if ident := opts.document_id:
        hits = core.knowledge_exact_part(state.DB, ident, opts.part, subset, knowledge.Hit)
    else:
        hits = await knowledge._search(uid, query, subset, limit, task.knowledge_cache, internal=internal)
    current = knowledge._scope(uid, scope.get("kb_ids", ()), scope.get("attachment_ids", ()))
    hits = core.knowledge_subset(hits, dates, recent, current)
    view = knowledge.hits_view(hits)

    def marked_page(doc_id, n):
        return core.knowledge_page_marker(state.DB, doc_id, n)

    return core.knowledge_result(query, hits, view, dates, marked_page, knowledge.NOTHING)


def records(doc, text, body):
    return core.lookup_rows(doc["name"], text, body, MAX_MATCHES)


@router.post("/records", response_model=dict[str, Any])
async def lookup(body: Lookup, request: Request):
    uid = request.state.user.id
    if issue := core.lookup_name(body.mode, body.query):
        raise HTTPException(422, {"code": "name", "message": issue})
    zone = media.user_zone(uid)
    today = datetime.fromtimestamp(clock.NOW(), zone).date()
    if not core.lookup_period(body, today):
        raise HTTPException(422, {"code": "period", "message": "проверьте начало и конец периода"})
    bases = knowledge.bases(uid)
    core.lookup_uploads(bases, lambda created: datetime.fromtimestamp(created, zone).date())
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
    if not core.knowledge_verify_bases(uid, bases, knowledge.visible_ids):
        raise HTTPException(409, {"code": "changed", "message": "Доступ к базе знаний изменился"})
    return core.lookup_finish(result, body.mode, request.state.user.is_admin, _DEADLINES, 1024)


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
    def read_text(doc_id, state):
        if state in ("ready", "done") or knowledge.complete_text(doc_id, conn):
            return contents(doc_id, conn)
        return None

    try:
        return core.knowledge_record_page(conn, uid, bases, body, today, read_text, MAX_MATCHES)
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
                rows = records(doc, contents(doc_id, conn), Lookup(mode="deadlines"))
                return core.knowledge_deadline(rows, body.key)

        async with SEARCH_SLOTS:
            from async_file import file_io
            found = await file_io(verify)
        auth.recheck(request)
        operations.check(uid)
        if not found or document(uid, doc_id)["kb_id"] != doc["kb_id"]:
            raise HTTPException(404, knowledge.DOC_GONE)
        core.deadline_keys(_DEADLINES, [(doc_id, body.key)], 1024)
    if body.shared:
        auth.require_admin(request)
    result = core.knowledge_mark_deadline(state.DB, uid, doc_id, doc["kb_id"], body)
    if result is None:
        raise HTTPException(404, knowledge.DOC_GONE)
    return result
