"""Full documents, private deadline marks and evidence from visible knowledge bases."""
import asyncio
import base64
from datetime import date, datetime, timedelta
import hashlib
import heapq
import html
import json
import re
from typing import Literal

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

router = APIRouter(prefix="/api/knowledge")
SEARCH_SLOTS = asyncio.Semaphore(2)
PASSWORD = re.compile(r"(?i)\b(пароль|password)([ \t]*[:=][ \t]*)([^\t\n\r]+)")
MARK = re.compile(r"(?i)\b(срок\w*|дедлайн|выполнить до|до|deadline|due)\b")
MEETING = re.compile(r"(?i)встреч|совещани|протокол|заседани|meeting")
DATE = re.compile(r"\b(?:\d{4}-\d\d-\d\d|\d{1,2}[./]\d{1,2}[./]\d{4})\b")
SHEET_ROW = re.compile(r"^(.+?) \[(\d+)] (.*)$")
PEOPLE = re.compile(r"(?i)(?:участники|присутствовали|ответственн\w*|исполнител\w*|сотрудник\w*|attendees|participants)\s*[:=]\s*([^\n\t]+)")
OBJECTS = re.compile(r"(?i)(?:объект\w*|проект\w*|площадк\w*|project|location)\s*[:=]\s*([^\n\t]+)")


def prepare(name, data, text):
    secrets = []

    def store(value):
        secrets.append(value)
        return f"⟦•••• {len(secrets)}⟧"

    if name.lower().endswith(".xlsx"):
        columns = {}
        lines = []
        for line in text.splitlines():
            row = SHEET_ROW.match(line)
            if row:
                cells = row[3].split("\t")
                sheet = row[1]
                for i, cell in enumerate(cells):
                    if cell.strip().casefold() in {"пароль", "password"}:
                        columns.setdefault(sheet, set()).add(i)
                    elif cell and i in columns.get(sheet, ()):
                        cells[i] = store(cell)
                line = f"{sheet} [{row[2]}] " + "\t".join(cells)
            lines.append(line)
        text = "\n".join(lines)
    text = PASSWORD.sub(lambda m: m[1] + m[2] + store(m[3]), text)
    return (text, security.encrypt(base64.b64encode(data).decode("ascii")), security.encrypt(json.dumps(secrets)) if secrets else None)


def document(uid, doc_id):
    row = state.DB.execute("SELECT id, kb_id, name FROM kb_documents WHERE id=? AND deleted IS NULL AND kb_id IS NOT NULL",
                           (doc_id,)).fetchone()
    if not row or not knowledge.visible_ids(uid, [row["kb_id"]]):
        raise HTTPException(404, knowledge.DOC_GONE)
    return row


def contents(doc_id, conn=None):
    return "".join(text[knowledge.OVERLAP if n > 1 else 0:] for n, text in (conn or state.DB).execute(
        "SELECT n,text FROM kb_chunks WHERE doc_id=? ORDER BY n", (doc_id,)))


@router.get("/documents/{doc_id}")
async def whole(doc_id: str, request: Request):
    doc = document(request.state.user.id, doc_id)
    row = state.DB.execute("SELECT secrets IS NULL FROM kb_originals WHERE doc_id=?", (doc_id,)).fetchone()
    return {"name": doc["name"], "text": contents(doc_id), "original": bool(row and row[0]), "masked": bool(row and not row[0])}


@router.get("/documents/{doc_id}/original")
async def original(doc_id: str, request: Request):
    uid = request.state.user.id
    doc = document(uid, doc_id)
    row = state.DB.execute("SELECT original FROM kb_originals WHERE doc_id=? AND secrets IS NULL", (doc_id,)).fetchone()
    if not row:
        raise HTTPException(404, knowledge.DOC_GONE)
    try:
        body = await asyncio.to_thread(lambda: base64.b64decode(security.decrypt(row[0]), validate=True))
    except (InvalidToken, ValueError):
        raise HTTPException(404, knowledge.DOC_GONE) from None
    document(uid, doc_id)
    return Response(body, media_type="application/octet-stream", headers={
        "Content-Disposition": media.disposition(doc["name"]), "Cache-Control": "no-store"})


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


@router.post("/documents/{doc_id}/excel")
async def excel(doc_id: str, body: ExcelQuery, request: Request):
    uid = request.state.user.id
    if not document(uid, doc_id)["name"].lower().endswith(".xlsx"):
        raise HTTPException(422, {"code": "format", "message": "выберите книгу XLSX"})
    # Use only the indexed, masked text. The encrypted original can contain private fields.
    async with SEARCH_SLOTS:
        auth.recheck(request)
        document(uid, doc_id)
        try:
            result = await asyncio.to_thread(table_analysis.indexed, contents(doc_id), SHEET_ROW, body)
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
    line_only: bool = False
    stable_order: bool = False
    start: date | None = None
    end: date | None = None
    offset: int = Field(0, ge=0, le=10_000)


def dated(line):
    match = DATE.search(line)
    if match:
        try:
            value = match[0]
            if "-" in value:
                return date.fromisoformat(value)
            d, m, y = map(int, re.split("[./]", value))
            return date(y, m, d)
        except ValueError:
            pass
    return None


def relations(lines, term):
    """Keep the original evidence for each match. Do not infer a job or a relationship from names alone."""
    for i, line in enumerate(lines):
        if term not in line.casefold():
            continue
        nearby = lines[max(0, i-2):i+3]
        context = "\n".join(s[:500] for s in nearby)
        people = [person.strip() for group in PEOPLE.findall(context) for person in re.split("[,;]", group)
                  if person.strip() and term not in person.casefold()]
        yield {"text": context, "people": list(dict.fromkeys(people)),
               "objects": OBJECTS.findall(context), "meetings": [s[:300] for s in nearby if MEETING.search(s)]}


def records(doc, text, body):
    term = body.query.strip().casefold()
    if any(v.strip().casefold() not in (doc["name"] + "\n" + text).casefold()
           for v in (term, body.subject) if v.strip()):
        return
    lines = text.splitlines()
    if body.mode == "mentions":
        for i, line in enumerate(lines, 1):
            at = line.casefold().find(term)
            if at >= 0:
                sheet = SHEET_ROW.match(line) if doc["name"].lower().endswith(".xlsx") else None
                location = f"{sheet[1]} [{sheet[2]}]" if sheet else str(i)
                yield {"text": line[max(0, at-300):at+500], "location": location, "key": i}
        return
    if body.mode == "person":
        hits = [line for line in lines if term in line.casefold()]
        yield {"count": len(hits), "text": "\n".join(line[:300] for line in hits[:3]) or doc["name"]}
        return
    if body.mode == "connections":
        yield from relations(lines, term)
        return
    meeting = MEETING.search(doc["name"])
    columns = {}
    who = body.who.strip().casefold()
    if body.mode == "meetings" and who and who not in text.casefold():
        return
    for i, line in enumerate(lines):
        date_source = line
        sheet = SHEET_ROW.match(line) if doc["name"].lower().endswith(".xlsx") else None
        if sheet:
            cells = sheet[3].split("\t")
            label = MARK if body.mode == "deadlines" else MEETING
            if sheet[1] not in columns:
                columns[sheet[1]] = next((j for j, cell in enumerate(cells) if label.search(cell)), None)
            col = columns[sheet[1]]
            if col is not None and col < len(cells):
                date_source = cells[col]
                if body.mode == "meetings" and not dated(date_source):
                    date_source = line
        if body.mode == "deadlines":
            if who and who not in line.casefold():
                continue
            if body.line_only and term not in line.casefold():
                continue
            if not MARK.search(line) and date_source == line:
                continue
            if marker := MARK.search(date_source):
                date_source = date_source[marker.end():] if dated(date_source[marker.end():]) else date_source
        elif not (MEETING.search(line) or (meeting and i < 4 and not MARK.search(line))
                  or (sheet and columns.get(sheet[1]) is not None)):
            continue
        day = dated(date_source) or (dated(doc["name"]) if i == 0 else None)
        if not day or (body.start and body.start > day) or (body.end and body.end < day):
            continue
        key = hashlib.sha256(f"{i}\n{line}".encode()).hexdigest()
        yield {"date": day.isoformat(), "text": line[:1000], "key": key}


@router.post("/records")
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
    return result


async def _export(uid, body, items):
    import chat_exports
    import file_tools
    import office_tools

    if not items:
        raise HTTPException(422, {"code": "empty", "message": "нет строк для выгрузки"})
    english = body.lang == "en"
    rows = [["Date", "Knowledge base", "Source", "Text"] if english else ["Дата", "База знаний", "Источник", "Текст"]]
    if body.mode == "deadlines":
        rows[0].append("Status" if english else "Статус")
    for item in items:
        row = [item.get("date", ""), item["base"], item["name"], item["text"]]
        if body.mode == "deadlines":
            states = ("Done", "Overdue", "Open") if english else ("Выполнено", "Просрочено", "В работе")
            row.append(states[0] if item["done"] else states[1] if item["overdue"] else states[2])
        rows.append(row)
    if body.export == "xlsx":
        raw = await asyncio.to_thread(office_tools.spreadsheet, rows)
    else:
        async with chat_exports.pdf_slot(uid):
            parts = ["<table>"]
            for i, row in enumerate(rows):
                tag = "th" if not i else "td"
                parts.append("<tr>" + "".join(f"<{tag}>{html.escape(v)}</{tag}>" for v in row) + "</tr>")
            parts.append("</table>")
            raw = await chat_exports.render_pdf_async(chat_exports._html_block("".join(parts)))
    return file_tools.download(f"{body.mode}.{body.export}", raw)


def _lookup(conn, uid, bases, body, today):
    done = set()
    if body.mode == "deadlines":
        done.update(map(tuple, conn.execute("SELECT doc_id,item FROM kb_completed WHERE user_id=?", (uid,))))
    total = 0

    def matches():
        nonlocal total
        for base in bases:
            if body.source.strip().casefold() not in base["name"].casefold():
                continue
            for doc in base["documents"]:
                if body.kind and not doc["name"].casefold().endswith("." + body.kind.lower().lstrip(".")):
                    continue
                if doc["state"] == "error" and not knowledge.complete_text(doc["id"], conn):
                    continue
                text = contents(doc["id"], conn)
                if body.mode == "mentions":
                    day = dated(doc["name"]) or dated(text[:500]) or doc["uploaded"]
                    if (body.start and body.start > day) or (body.end and body.end < day):
                        continue
                for item in records(doc, text, body):
                    if body.mode == "mentions":
                        item["date"] = day.isoformat()
                    if total >= 100_000:
                        raise HTTPException(413, {"code": "too_large", "message": "Слишком много совпадений, уточните запрос"})
                    if body.mode == "deadlines":
                        item.update(done=(doc["id"], item["key"]) in done, overdue=item["date"] < today)
                        if ((body.status == "done" and not item["done"])
                                or (body.status in ("open", "overdue") and item["done"])
                                or (body.status == "overdue" and not item["overdue"])):
                            continue
                    total += 1
                    yield dict(item, id=doc["id"], name=doc["name"], base=base["name"])

    select = heapq.nlargest if body.mode == "meetings" or body.recent else heapq.nsmallest
    result = select(body.offset + body.limit, matches(), key=lambda i: (
        not body.stable_order and i.get("done", False), i.get("date", ""), i["name"], i["id"], i.get("key", "")))
    return {"items": result[body.offset:], "total": total}


class Mark(BaseModel):
    key: str = Field(pattern=r"^[a-f0-9]{64}$")
    done: bool


@router.put("/documents/{doc_id}/deadline")
async def mark(doc_id: str, body: Mark, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    doc = document(uid, doc_id)
    if not any(row["key"] == body.key for row in records(doc, contents(doc_id), Lookup(mode="deadlines"))):
        raise HTTPException(404, knowledge.DOC_GONE)
    state.DB.execute("INSERT OR IGNORE INTO kb_completed(user_id,doc_id,item) VALUES (?,?,?)" if body.done else
                     "DELETE FROM kb_completed WHERE user_id=? AND doc_id=? AND item=?", (uid, doc_id, body.key))
    return {"done": body.done}
