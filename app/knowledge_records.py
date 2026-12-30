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
from studio_native import core, execute

router = APIRouter(prefix="/api/knowledge")
SEARCH_SLOTS = asyncio.Semaphore(2)
MAX_MATCHES = 100_000
# Документ после индексации неизменяем. Сохраняем только ключи недавно показанных
# сроков. Доступ к документу проверяется заново даже при попадании в кэш.
_DEADLINES = {}


def prepare(name, data):
    import document_worker
    return core.knowledge_ingest_document(name, data, knowledge.documents, document_worker, security.encrypt, knowledge.EMPTY)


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
    return await execute(core.knowledge_read_original(uid, doc_id, security.decrypt, InvalidToken))


@router.post("/documents/{doc_id}/show/{number}")
async def reveal(doc_id: str, number: int, request: Request):
    return core.knowledge_reveal_field(request.state.user.id, doc_id, number, security.decrypt, InvalidToken)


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
        return await execute(core.knowledge_sheet(uid, doc_id, body, request, table_analysis))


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
    zone = media.user_zone(uid)
    return await execute(core.knowledge_filtered(task, args["query"], scope, opts,
                                                 lambda created: datetime.fromtimestamp(created, zone).date(), internal))


@router.post("/records", response_model=dict[str, Any])
async def lookup(body: Lookup, request: Request):
    return await execute(core.knowledge_lookup(request, request.state.user.id, body, SEARCH_SLOTS))


def _read_records(reader, uid, bases, body, today):
    with reader() as conn:
        return _lookup(conn, uid, bases, body, today)


async def _export_pdf(uid, rows):
    import chat_exports

    async with chat_exports.pdf_slot(uid):
        table = core.record_html(rows, chat_exports.LANDSCAPE)
        return await chat_exports.render_pdf_async(chat_exports._html_block(table))


def _lookup(conn, uid, bases, body, today):
    layout = knowledge.CHUNK_CHARS, knowledge.OVERLAP
    try:
        return core.knowledge_record_page(conn, uid, bases, body, today, layout, MAX_MATCHES)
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
    found = None
    if (doc_id, body.key) not in _DEADLINES:
        reader = db.reader(state.DB)

        def verify():
            with reader() as conn:
                return core.knowledge_deadline_present(conn, doc, body.key, knowledge.OVERLAP)

        async with SEARCH_SLOTS:
            from async_file import file_io
            found = await file_io(verify)
    return core.knowledge_deadline_commit(state.DB, uid, doc_id, doc, body, request, found)
