"""Персональные напоминания, ежедневный обзор выбранных пользователем источников."""
import asyncio
from collections import Counter
from datetime import timedelta
from hashlib import sha256
import html
import json
import logging
import re
from urllib.parse import urljoin
from xml.etree.ElementTree import ParseError

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
from fastapi import APIRouter, HTTPException, Request
import httpx
from lxml.etree import ParserError
from pydantic import BaseModel, Field

import auth
import cleaner_route
import clock
import operations
import state
from studio_native import core
import web
import web_page
import work_notes as notes

router = APIRouter(prefix="/api/knowledge/work")
log = logging.getLogger("studio")
RUNNING = set()
SLOTS = asyncio.Semaphore(3)


def allowed():
    if not cleaner_route.web_allowed(None):
        raise HTTPException(409, {"code": "cleaner", "message": cleaner_route.WEB_ONLY})


def next_time(uid, hour, *, tomorrow=False):
    now = notes.local_now(uid)
    at = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if tomorrow or at <= now:
        at += timedelta(days=1)
    return at.timestamp()


def summary(text, topic):
    """Два содержательных предложения в порядке оригинала, без генерации новых утверждений."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text[:30000]) if s.strip()][:250]
    if not sentences:
        return ""
    def terms(value):
        return set(re.findall(r"[\w-]{4,}", notes.folded(value)))
    words = [terms(s) for s in sentences]
    focus = terms(topic)
    counts = Counter(w for group in words for w in group)
    def score(i):
        group = words[i]
        return (len(focus & group), sum(counts[w] for w in group) / max(1, len(group)) ** .5)
    best = sorted(range(len(sentences)), key=score, reverse=True)[:2]
    return " ".join(sentences[i] for i in sorted(best))[:650]


def parse(raw, kind, encoding, url, topic):
    if kind not in web_page.FEEDS:
        title, text = web_page._extract(raw, kind, encoding)
        if not text.strip():
            raise ValueError("empty")
        return [{"url": url, "title": title[:250] or url, "summary": summary(text, topic), "published": ""}]
    root = fromstring(raw, forbid_dtd=True)
    stories = []
    for entry in root.iter():
        if entry.tag.split("}")[-1] not in {"item", "entry"}:
            continue
        values = {}
        for node in entry:
            key = node.tag.split("}")[-1]
            if key == "link" and node.get("rel", "alternate") != "alternate":
                continue
            value = node.get("href") if key == "link" else None
            value = value or "".join(node.itertext()).strip()
            values[key] = " ".join(html.unescape(re.sub(r"<[^>]{0,500}>", " ", value)).split())
        link = urljoin(url, values.get("link", ""))
        try:
            core.web_page_target(link)
        except ValueError:
            link = url
        text = values.get("description") or values.get("summary") or values.get("content") or values.get("encoded", "")
        title = values.get("title", "")
        if title or text:
            stories.append({"url": link[:2048], "title": title[:250] or url, "summary": summary(text, topic),
                            "published": (values.get("pubDate") or values.get("published") or values.get("updated", ""))[:80]})
        if len(stories) == 40:
            break
    if not stories and root.tag.split("}")[-1] not in {"rss", "feed", "RDF"}:
        raise ValueError("feed")
    return stories


async def source(url, topic):
    try:
        async with clock.TIMEOUT(web_page.TIMEOUT):
            data = await web_page._fetch(url, feed=True)
        return await asyncio.to_thread(parse, *data, url, topic)
    except (ValueError, LookupError, OSError, TimeoutError, ParserError, ParseError,
            DefusedXmlException, httpx.InvalidURL, httpx.HTTPError):
        return None


class Topic(BaseModel):
    query: str = Field(min_length=1, max_length=web.QUERY_MAX)


async def search_topic(query):
    allowed()
    return await web.call("web_search", json.dumps({"query": query}), None, ["search"],
                          web_on=lambda: cleaner_route.web_allowed(None))


@router.post("/research")
async def research(body: Topic, request: Request):
    allowed()
    if not body.query.strip():
        raise HTTPException(422, {"code": "query", "message": "укажите тему"})
    async with SLOTS:
        auth.recheck(request)
        result = await search_topic(body.query)
    auth.recheck(request)
    allowed()
    if not result.get("results"):
        raise HTTPException(404, {"code": "empty", "message": "нет результатов поиска"})
    return {"text": result["text"], "links": result["results"], "created": clock.NOW()}


async def topic_stories(topic):
    result = await search_topic(topic)
    if not result.get("results"):
        return None
    blocks = result["text"].split("\n\n")
    return [{**story, "summary": summary(block.partition(story["url"])[2], topic)}
            for block, story in zip(blocks, result["results"])]


def latest(uid, ident):
    row = notes.get(uid, ident, owner=True)
    if row["kind"] != "monitor":
        raise HTTPException(404, notes.GONE)
    return row


@router.get("/items/{ident}/digests")
async def digests(ident: str, request: Request):
    latest(request.state.user.id, ident)
    return {"items": [notes.decode(row[0]) for row in state.DB.execute(
        "SELECT body_enc FROM work_digests WHERE item_id=? ORDER BY day DESC LIMIT 31", (ident,))]}


def collect(ident, note, day, pages):
    seen = set()
    stories, failed = [], []
    current = set()
    first = True
    for row in state.DB.execute("SELECT body_enc FROM work_digests WHERE item_id=? ORDER BY day DESC LIMIT 31", (ident,)):
        previous = notes.decode(row[0])
        if previous["revision"] != note["revision"]:
            continue
        seen.update(previous["seen"])
        if previous["day"] == day:
            first = False
            stories = previous["stories"]
            current.update(previous["seen"])
    previous_count = len(stories)
    term = notes.folded(note["note"]["match"])
    for url, page in pages:
        if page is None:
            failed.append(url)
            continue
        for entry in page:
            if term and term not in notes.folded(entry["title"] + " " + entry["summary"]):
                continue
            key = sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()
            if key not in seen and key not in current and len(stories) < 50:
                stories.append({**entry, "source": url})
            current.add(key)
    return {"revision": note["revision"], "day": day, "stories": stories, "failed": failed,
            "first": first,
            "added": len(stories) - previous_count,
            "seen": sorted(current), "created": clock.NOW()}


async def run(uid, ident, request=None):
    if ident in RUNNING:
        raise HTTPException(409, {"code": "busy", "message": "сводка уже готовится"})
    allowed()
    item = notes.view(uid, latest(uid, ident))
    note = item["note"]
    if note["status"] != "active":
        raise HTTPException(409, {"code": "inactive", "message": "сначала включите подписку"})

    def check():
        if request is not None:
            auth.recheck(request)
        operations.check(uid)
        allowed()
        if latest(uid, ident)["revision"] != item["revision"]:
            raise HTTPException(409, notes.CHANGED)

    async def read(url):
        async with SLOTS:
            check()
            return url, await source(url, note["title"])

    RUNNING.add(ident)
    try:
        pages = await asyncio.gather(*(read(url) for url in note["sources"]))
        if note["search_topic"]:
            async with SLOTS:
                check()
                pages.append((note["title"], await topic_stories(note["title"])))
        check()
        moment = notes.local_now(uid)
        day = moment.date().isoformat()
        result = collect(ident, item, day, pages)
        at = next_time(uid, note["hour"], tomorrow=True)
        if result["failed"]:
            at = min(at, clock.NOW() + 3600)
        with state.transaction(immediate=True):
            state.DB.execute("INSERT OR REPLACE INTO work_digests(item_id,day,created,body_enc) VALUES(?,?,?,?)",
                             (ident, day, clock.NOW(), notes.encode(result)))
            state.DB.execute("DELETE FROM work_digests WHERE item_id=? AND day<?",
                             (ident, str(moment.date() - timedelta(days=30))))
            state.DB.execute("UPDATE work_items SET next_run=? WHERE id=?", (at, ident))
        return result
    finally:
        RUNNING.discard(ident)


@router.post("/items/{ident}/refresh")
async def refresh(ident: str, request: Request):
    return await run(request.state.user.id, ident, request)


def reminders():
    rows = state.DB.execute(notes.SELECT + """ JOIN users u ON u.id=w.user_id
         WHERE u.disabled=0 AND w.active=1 AND w.reminder IS NOT NULL""")
    pending = {}
    for row in rows.fetchall():
        uid = row["user_id"]
        today = notes.local_now(uid).date().isoformat()
        if row["reminder"] > today:
            continue
        try:
            due = notes.decode(row["body_enc"])["day"]
            stamp = "late" if today > due and row["kind"] == "task" else "due" if today >= due else "before"
            if row["notified"] == stamp:
                continue
            operations.check(uid)
        except HTTPException:
            continue
        state.DB.execute("UPDATE work_items SET notified=? WHERE id=?", (stamp, row["id"]))
        pending[uid] = row["id"] if uid not in pending else None
    for uid, ident in pending.items():
        notes.notify(uid, ident)


async def tick():
    reminders()
    if not cleaner_route.web_allowed(None):
        return
    due = state.DB.execute("""SELECT w.id,w.user_id,w.revision FROM work_items w JOIN users u ON u.id=w.user_id
        WHERE u.disabled=0 AND w.next_run<=? ORDER BY w.next_run LIMIT 10""", (clock.NOW(),)).fetchall()

    async def daily(ident, uid, revision):
        with operations.bind(uid):
            try:
                operations.check(uid)
                if latest(uid, ident)["revision"] != revision:
                    return
                result = await run(uid, ident)
                if result["added"] or result["failed"] and result["first"]:
                    notes.notify(uid, ident)
            except HTTPException:
                state.DB.execute("UPDATE work_items SET next_run=? WHERE id=? AND revision=? AND next_run<=?",
                                 (clock.NOW() + 3600, ident, revision, clock.NOW()))
    await asyncio.gather(*(daily(*row) for row in due))


async def watch():
    while True:
        try:
            await tick()
        except Exception:
            log.warning("Не удалось обновить рабочие записи")
        await clock.SLEEP(60)
