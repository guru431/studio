"""Рабочие записи. История версий личная, в проект можно открыть текущую редакцию."""
from datetime import date, datetime, timedelta
from hashlib import sha256
from io import BytesIO
import json
import re
from typing import Annotated, Literal
from uuid import uuid4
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
GONE = {"code": "gone", "message": "запись недоступна"}
CHANGED = {"code": "changed", "message": "запись изменилась, откройте её заново"}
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
        if not self.title.strip() or any(not step.label.strip() for step in self.steps):
            raise ValueError("title")
        if self.remind_before is not None and (not self.day or self.day.year < 2):
            raise ValueError("day")
        if self.kind == "rule" and (not self.trigger or not self.steps):
            raise ValueError("rule")
        if self.kind == "monitor":
            if not self.sources and not self.search_topic:
                raise ValueError("sources")
            for url in self.sources:
                core.web_page_target(url)
        elif self.sources or self.search_topic:
            raise ValueError("sources")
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
    return security.encrypt(json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def decode(blob):
    try:
        return json.loads(security.decrypt(blob))
    except (InvalidToken, ValueError):
        raise HTTPException(409, {"code": "unreadable", "message": "не удалось прочитать запись"}) from None


def local_now(uid):
    return datetime.fromtimestamp(clock.NOW(), media.user_zone(uid))


def notify(uid, ident=None):
    target = "chat?new=1&work=1" + (f"&item={ident}" if ident else "")
    push.notify_later(uid, {"ru": "Проверьте рабочие записи", "en": "Check your work notes"},
                      target, f"work-{ident or 'notes'}", title=push.STUDIO)


SELECT = """SELECT w.*, v.body_enc FROM work_items w JOIN work_versions v
            ON v.item_id=w.id AND v.revision=w.revision """
VISIBLE = """(w.user_id=:uid OR (w.shared=1 AND w.project_id IN (
    SELECT p.id FROM chat_projects p JOIN users u ON u.id=p.user_id
    JOIN chat_project_members g ON g.project_id=p.id
    WHERE p.user_id=w.user_id AND p.inbox=0 AND u.disabled=0 AND g.user_id=:uid
    AND (g.expires IS NULL OR g.expires>:now))))"""


def get(uid, ident, *, owner=False):
    row = state.DB.execute(SELECT + "WHERE w.id=:id AND " + VISIBLE,
                           {"id": ident, "uid": uid, "now": clock.NOW()}).fetchone()
    if not row or (owner and row["user_id"] != uid):
        raise HTTPException(404, GONE)
    return row


def visible(uid):
    return state.DB.execute(SELECT + "WHERE " + VISIBLE + " ORDER BY w.changed DESC, w.id",
                            {"uid": uid, "now": clock.NOW()})


def view(uid, row, *, full=True):
    note = decode(row["body_enc"])
    if not full:
        note = {key: note[key] for key in ("kind", "title", "people", "place", "day", "audience", "status")}
    return {"id": row["id"], "revision": row["revision"], "project_id": row["project_id"],
            "shared": bool(row["shared"] and row["project_id"]), "owner": uid == row["user_id"],
            "changed": row["changed"], "note": note}


@router.get("")
async def catalogue(request: Request):
    uid = request.state.user.id
    return {"items": [view(uid, row, full=False) for row in visible(uid)],
            "today": local_now(uid).date().isoformat()}


def documents(note):
    ids = {step.document for step in note.steps if step.document and not step.exception.strip()}
    if note.material:
        ids.add(note.material)
    return ids


def save(uid, body, previous=None, event_key=None):
    if (previous["revision"] if previous else 0) != body.revision:
        raise HTTPException(409, CHANGED)
    note = body.note
    if previous and previous["kind"] != note.kind:
        raise HTTPException(409, CHANGED)
    if body.project_id:
        project = chat_projects.access(uid, body.project_id)
        if body.share and (not chat_projects.owned(uid, body.project_id) or project["inbox"]):
            raise HTTPException(403, {"code": "owner", "message": "публиковать может только владелец проекта"})
    if body.share and (not body.project_id or note.status not in {"active", "done"} or note.kind in {"monitor", "rule"}):
        raise HTTPException(422, {"code": "publish", "message": "проверьте проект и статус публикации"})
    for doc in documents(note):
        records.document(uid, doc)
    active = note.status == "active"
    suggest = active and any(rules_for(uid, note, body.project_id))
    now = clock.NOW()
    reminder = None
    if active and note.remind_before is not None:
        reminder = (note.day - timedelta(days=note.remind_before)).isoformat()
    schedule = None
    if active and note.kind == "monitor":
        import work_news
        work_news.allowed()
        schedule = work_news.next_time(uid, note.hour)
    ident = previous["id"] if previous else uuid4().hex
    revision = body.revision + 1
    sealed = encode(note.model_dump(mode="json"))
    if not previous and state.DB.execute("SELECT count(*) FROM work_items WHERE user_id=?", (uid,)).fetchone()[0] >= 1000:
        raise HTTPException(409, {"code": "quota", "message": "достигнут предел рабочих записей"})
    if schedule and state.DB.execute(
            "SELECT count(*) FROM work_items WHERE user_id=? AND next_run IS NOT NULL AND id<>?",
            (uid, ident)).fetchone()[0] >= 10:
        raise HTTPException(409, {"code": "quota", "message": "доступно до десяти подписок"})
    operations.check(uid)
    with state.transaction(immediate=True):
        if previous:
            changed = state.DB.execute("""UPDATE work_items SET revision=?,changed=?,project_id=?,shared=?,
                active=?,notified=CASE WHEN reminder IS ? THEN notified END,reminder=?,next_run=?
                WHERE id=? AND user_id=? AND revision=?""",
                (revision, now, body.project_id, body.share, active, reminder, reminder, schedule,
                 ident, uid, body.revision))
            if not changed.rowcount:
                raise HTTPException(409, CHANGED)
        else:
            state.DB.execute("""INSERT INTO work_items(id,user_id,project_id,shared,kind,revision,changed,active,
                event_key,reminder,next_run) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (ident, uid, body.project_id, body.share, note.kind, revision, now, active, event_key, reminder, schedule))
        state.DB.execute("INSERT INTO work_versions(item_id,revision,created,body_enc) VALUES (?,?,?,?)",
                         (ident, revision, now, sealed))
    if body.share:
        members = state.DB.execute("""SELECT user_id FROM chat_project_members
            WHERE project_id=? AND (expires IS NULL OR expires>?)""", (body.project_id, now))
        for member in members.fetchall():
            notify(member[0], ident)
    result = view(uid, get(uid, ident))
    result["suggestions"] = suggest
    return result


@router.post("/items", status_code=201)
async def create(body: Save, request: Request):
    return save(request.state.user.id, body)


@router.put("/items/{ident}")
async def update(ident: str, body: Save, request: Request):
    uid = request.state.user.id
    return save(uid, body, get(uid, ident, owner=True))


@router.get("/items/{ident}")
async def details(ident: str, request: Request):
    uid = request.state.user.id
    item = view(uid, get(uid, ident))
    if item["owner"]:
        item["history"] = [dict(row) for row in state.DB.execute(
            "SELECT revision,created FROM work_versions WHERE item_id=? ORDER BY revision DESC", (ident,))]
    return item


@router.get("/items/{ident}/versions/{revision}")
async def version(ident: str, revision: int, request: Request):
    get(request.state.user.id, ident, owner=True)
    row = state.DB.execute("SELECT body_enc FROM work_versions WHERE item_id=? AND revision=?",
                           (ident, revision)).fetchone()
    if not row:
        raise HTTPException(404, GONE)
    return decode(row[0])


@router.delete("/items/{ident}", status_code=204)
async def remove(ident: str, revision: int, request: Request):
    uid = request.state.user.id
    get(uid, ident, owner=True)
    operations.check(uid)
    if not state.DB.execute("DELETE FROM work_items WHERE id=? AND user_id=? AND revision=?",
                            (ident, uid, revision)).rowcount:
        raise HTTPException(409, CHANGED)


@router.post("/events")
async def receive(body: Event, request: Request):
    """Идемпотентная выгрузка из внешней системы. Без публикации и запуска сетевых операций."""
    uid = request.state.user.id
    if body.note.kind in {"monitor", "rule"}:
        raise HTTPException(422, {"code": "event", "message": "этот вид записи нельзя импортировать"})
    key = sha256(json.dumps([body.source, body.external_id]).encode()).hexdigest()
    old = state.DB.execute(SELECT + "WHERE w.user_id=? AND w.event_key=?", (uid, key)).fetchone()
    if old and decode(old["body_enc"]) == body.note.model_dump(mode="json"):
        return {**view(uid, old), "duplicate": True}
    item = save(uid, Save(note=body.note, revision=body.revision), old, key)
    if (not old and body.note.kind in {"meeting", "trip", "task"}) or item["suggestions"]:
        notify(uid, item["id"])
    return {**item, "duplicate": False}


def folded(value):
    return value.casefold().replace("ё", "е").strip()


def rules_for(uid, note, pid):
    haystack = folded("\n".join((note.title, note.text, note.people, note.place)))
    for row in state.DB.execute(SELECT + "WHERE w.user_id=? AND w.kind='rule' AND w.active=1", (uid,)):
        if row["project_id"] and row["project_id"] != pid:
            continue
        rule = decode(row["body_enc"])
        if rule["trigger"] == note.kind and folded(rule["match"]) in haystack:
            yield rule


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
    result["matches"] = [{"id": hit.doc_id, "name": hit.doc_name, "part": hit.n, "text": hit.text} for hit in hits]
    for doc in {row["id"] for group in result.values() for row in group}:
        records.document(uid, doc)
    return result


@router.post("/items/{ident}/brief")
async def brief(ident: str, body: Brief, request: Request):
    uid = request.state.user.id
    item = view(uid, get(uid, ident))
    note = Note.model_validate(item["note"])
    query = body.query.strip() or (note.place or re.split("[,;\n]", note.people)[0] or note.title).strip()[:120]
    sources = await evidence(uid, body, query, request)
    if get(uid, ident)["revision"] != item["revision"]:
        raise HTTPException(409, CHANGED)
    pid = item["project_id"]
    keys = {folded(x) for x in [query, note.place, *re.split("[,;\n]", note.people)] if x.strip()}
    related = []
    for row in visible(uid):
        if row["id"] == ident or row["kind"] in {"rule", "monitor", "template"}:
            continue
        other = view(uid, row)
        data = other["note"]
        if data["status"] == "archived":
            continue
        content = folded("\n".join(data[k] for k in ("title", "people", "place", "text")))
        if not (pid and row["project_id"] == pid or any(k in content for k in keys)):
            continue
        if data["day"] and (body.start and data["day"] < str(body.start) or body.end and data["day"] > str(body.end)):
            continue
        related.append(other)
    related.sort(key=lambda i: (i["note"]["kind"] == "task" and i["note"]["status"] == "active",
                                i["note"]["day"] or ""), reverse=True)
    rules = list(rules_for(uid, note, pid))
    proposed = [step["label"] for rule in rules for step in rule["steps"]]
    for other in related:
        data = other["note"]
        if data["kind"] == "task" and data["status"] == "active":
            proposed.append(data["title"])
        if data["kind"] == "rider" and data["status"] == "active":
            proposed.extend(step["label"] for step in data["steps"])
            if not data["steps"] and data["text"].strip():
                proposed.append(data["text"].strip()[:300])
    proposed.extend(r["text"][:300] for r in sources.get("deadlines", []) if not r["done"])
    proposed.extend(step.label for step in note.steps if not step.done and not step.exception)
    news = []
    for row in state.DB.execute("""SELECT w.id,w.project_id,d.day,d.body_enc FROM work_items w JOIN work_digests d
            ON d.item_id=w.id WHERE w.user_id=? AND w.active=1 AND d.day=(
            SELECT max(day) FROM work_digests WHERE item_id=w.id)""", (uid,)):
        for story in decode(row["body_enc"])["stories"]:
            if pid and row["project_id"] == pid or any(k in folded(story["title"] + " " + story["summary"]) for k in keys):
                news.append(story)
    return {"query": query, "sources": sources, "related": related[:50], "more": len(related) > 50,
            "rules": [r["title"] for r in rules], "proposed": list(dict.fromkeys(proposed))[:50], "news": news[:10]}


@router.post("/items/{ident}/package")
async def package(ident: str, request: Request):
    uid = request.state.user.id
    row = get(uid, ident)
    note = Note.model_validate(decode(row["body_enc"]))
    if not note.steps or any(not (s.done or s.exception.strip()) for s in note.steps):
        raise HTTPException(409, {"code": "incomplete", "message": "проверьте все пункты или укажите исключения"})
    result = BytesIO()
    manifest = [note.title, note.day.isoformat() if note.day else "", note.place, note.people, note.text, ""]
    with ZipFile(result, "w") as archive:
        steps = list(note.steps)
        if note.material and not any(s.document == note.material for s in steps):
            steps.insert(0, Step(label=note.title, document=note.material, done=True))
        for i, step in enumerate(steps, 1):
            line = f"{i}. {step.label}"
            if step.exception.strip():
                line += " — " + step.exception
            elif step.document:
                doc, data = await records.read_original(uid, step.document)
                auth.recheck(request)
                if result.tell() + len(data) > MAX_PACKAGE:
                    raise HTTPException(413, {"code": "size", "message": "пакет больше 64 МиБ"})
                name = str(i) + "-" + re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", doc["name"])
                archive.writestr(name, data)
                line += " — " + name
            manifest.append(line)
        archive.writestr("checklist.txt", "\n".join(manifest).encode("utf-8-sig"))
    if get(uid, ident)["revision"] != row["revision"]:
        raise HTTPException(409, CHANGED)
    for doc in documents(note):
        records.document(uid, doc)
    return Response(result.getvalue(), media_type="application/zip", headers={
        "Content-Disposition": media.disposition("documents.zip"), "Cache-Control": "no-store"})
