"""Рабочие записи. История версий личная, в проект можно открыть текущую редакцию."""
from datetime import date, datetime
from io import BytesIO
from typing import Annotated, Literal
from zipfile import ZipFile

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

import auth
import chat_projects
import clock
import db
import knowledge
import knowledge_records as records
import media
import operations
import push
import security
import state
from async_file import file_io
from studio_native import core

router = APIRouter(prefix="/api/knowledge/work")
ID = Annotated[str, Field(min_length=1, max_length=64)]
Kind = Literal["note", "meeting", "task", "trip", "rider", "material", "policy", "template", "rule", "monitor"]
Trigger = Literal["meeting", "trip", "note", "task", "material", "rider", "policy"]
MAX_PACKAGE = 64 * 1024 * 1024


class Step(BaseModel):
    label: str = Field(min_length=1, max_length=300)
    done: bool = False
    document: ID | None = None
    exception: str = Field("", max_length=300)


class Note(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Kind
    title: str = Field(min_length=1, max_length=200)
    text: str = Field("", max_length=30000)
    people: str = Field("", max_length=500)
    place: str = Field("", max_length=180)
    audience: str = Field("", max_length=300)
    material: ID | None = None
    day: date | None = None
    remind_before: int | None = Field(None, ge=0, le=365)
    status: Literal["draft", "active", "done", "archived"] = "draft"
    steps: list[Step] = Field(default_factory=list, max_length=50)
    sources: list[Annotated[str, Field(min_length=1, max_length=1000)]] = Field(default_factory=list, max_length=10)
    search_topic: bool = False
    hour: int = Field(8, ge=0, le=23)
    trigger: Trigger | None = None
    match: str = Field("", max_length=120)

    @model_validator(mode="after")
    def valid(self):
        core.work_validate(self)
        return self


class Save(BaseModel):
    note: Note
    project_id: ID | None = None
    share: bool = False
    revision: int = Field(0, ge=0)


class Event(BaseModel):
    source: str = Field(min_length=1, max_length=80)
    external_id: str = Field(min_length=1, max_length=180)
    note: Note
    revision: int = Field(0, ge=0)


def encode(data):
    return security.encrypt(core.json_encode(data, ensure_ascii=False, separators=(",", ":")))


def decode(blob):
    try:
        return core.json_decode(security.decrypt(blob))
    except (InvalidToken, ValueError):
        raise HTTPException(409, {"code": "unreadable", "message": "не удалось прочитать запись"}) from None


def local_now(uid):
    return datetime.fromtimestamp(clock.NOW(), media.user_zone(uid))


def notify(uid, ident=None):
    target = "chat?new=1&work=1" + (f"&item={ident}" if ident else "")
    push.notify_later(uid, {"ru": "Проверьте рабочие записи", "en": "Check your work notes"},
                      target, f"work-{ident or 'notes'}", title=push.STUDIO)


def store(uid):
    return core.WorkRecords(state.DB, uid, clock.NOW, decode, HTTPException)


@router.get("")
async def catalogue(request: Request):
    uid = request.state.user.id
    return {"items": store(uid).catalogue(), "today": local_now(uid).date().isoformat()}


def schedule(uid, hour):
    import work_news
    work_news.allowed()
    return work_news.next_time(uid, hour)


def save(uid, body, ident=None, event=None):
    return store(uid).save(body, chat_projects, records.document, schedule, encode,
                           operations.check, notify, id=ident, event=event)


@router.post("/items", status_code=201)
async def create(body: Save, request: Request):
    return save(request.state.user.id, body)


@router.put("/items/{ident}")
async def update(ident: str, body: Save, request: Request):
    return save(request.state.user.id, body, ident)


@router.get("/items/{ident}")
async def details(ident: str, request: Request):
    return store(request.state.user.id).item(ident, history=True)


@router.get("/items/{ident}/versions/{revision}")
async def version(ident: str, revision: int, request: Request):
    return store(request.state.user.id).version(ident, revision)


@router.delete("/items/{ident}", status_code=204)
async def remove(ident: str, revision: int, request: Request):
    store(request.state.user.id).remove(ident, revision, operations.check)


@router.post("/events")
async def receive(body: Event, request: Request):
    """Идемпотентная выгрузка из внешней системы. Без публикации и запуска сетевых операций."""
    return save(request.state.user.id, body, event=(body.source, body.external_id))


class Brief(BaseModel):
    query: str = Field("", max_length=120)
    bases: list[ID] = Field(default_factory=list, max_length=50)
    start: date | None = None
    end: date | None = None


async def evidence(uid, body, query, request):
    if not body.bases or not query:
        return {}
    filters = dict(query=query, start=body.start, end=body.end, limit=12)
    queries = [records.Lookup(mode=mode, **filters) for mode in ("meetings", "deadlines", "connections")]

    def lookup():
        with reader() as conn:
            return {q.mode: records._lookup(conn, uid, bases, q, today)["items"] for q in queries}

    async with records.SEARCH_SLOTS:
        auth.recheck(request)
        bases, today = core.knowledge_query_start(uid, queries[0], media.user_zone, clock.NOW, knowledge.bases, HTTPException)
        bases = [b for b in bases if b["id"] in body.bases]
        if len(bases) != len(set(body.bases)):
            raise HTTPException(404, knowledge.DOC_GONE)
        reader = db.reader(state.DB)
        result = await file_io(lookup)
        auth.recheck(request)
        hits = await knowledge.search(uid, query, kb_ids=body.bases, k=8, internal=True)
    auth.recheck(request)
    core.work_evidence(uid, result, hits, records.document)
    return result


@router.post("/items/{ident}/brief")
async def brief(ident: str, body: Brief, request: Request):
    uid = request.state.user.id
    work = store(uid)
    item = work.item(ident)
    item["note"] = Note.model_validate(item["note"]).model_dump(mode="json")
    query = core.work_query(item["note"], body.query)
    sources = await evidence(uid, body, query, request)
    return core.work_brief(work, item, body, query, sources)


@router.post("/items/{ident}/package")
async def package(ident: str, request: Request):
    uid = request.state.user.id
    work = store(uid)
    item = work.item(ident)
    note = Note.model_validate(item["note"])
    plan = core.WorkPackage(note.model_dump(mode="json"), HTTPException)
    result = BytesIO()
    with ZipFile(result, "w") as archive:
        for index, document in plan.files:
            doc, data = await records.read_original(uid, document)
            auth.recheck(request)
            name = plan.member(index, doc["name"], result.tell(), len(data), MAX_PACKAGE, HTTPException)
            archive.writestr(name, data)
        archive.writestr("checklist.txt", plan.checklist())
    plan.verify(work, item, records.document)
    return Response(result.getvalue(), media_type="application/zip", headers={
        "Content-Disposition": media.disposition("documents.zip"), "Cache-Control": "no-store"})
