"""Персональные напоминания, ежедневный обзор выбранных пользователем источников."""
import asyncio
import logging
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
    return core.work_next_time(notes.local_now(uid), hour, tomorrow)


def parse(raw, kind, encoding, url, topic):
    if kind in web_page.FEEDS:
        return core.work_feed(fromstring(raw, forbid_dtd=True), url, topic)
    title, text = web_page._extract(raw, kind, encoding)
    if not text.strip():
        raise ValueError("empty")
    return [{"url": url, "title": title[:250] or url, "summary": core.work_summary(text, topic), "published": ""}]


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
    return await web.call("web_search", core.json_encode({"query": query}), None, ["search"],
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
    return core.work_topic(await search_topic(topic), topic)


@router.get("/items/{ident}/digests")
async def digests(ident: str, request: Request):
    return {"items": core.work_digests(notes.store(request.state.user.id), ident)}


async def run(uid, ident, request=None):
    if ident in RUNNING:
        raise HTTPException(409, {"code": "busy", "message": "сводка уже готовится"})
    allowed()
    work = notes.store(uid)
    item = work.item(ident, monitor=True)
    note = item["note"]
    if note["status"] != "active":
        raise HTTPException(409, {"code": "inactive", "message": "сначала включите подписку"})

    def check():
        if request is not None:
            auth.recheck(request)
        operations.check(uid)
        allowed()
        work.recheck(ident, item["revision"], monitor=True)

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
        return core.work_publish(work, item, pages, notes.local_now(uid).date(), next_time, clock.NOW, notes.encode)
    finally:
        RUNNING.discard(ident)


@router.post("/items/{ident}/refresh")
async def refresh(ident: str, request: Request):
    return await run(request.state.user.id, ident, request)


def reminders():
    core.work_reminders(state.DB, notes.local_now, notes.decode, operations.check, notes.notify, HTTPException)


async def tick():
    reminders()
    if not cleaner_route.web_allowed(None):
        return
    due = core.work_due(state.DB, clock.NOW())

    async def daily(ident, uid, revision):
        with operations.bind(uid):
            try:
                operations.check(uid)
                if notes.store(uid).monitor_revision(ident) != revision:
                    return
                result = await run(uid, ident)
                if result["added"] or result["failed"] and result["first"]:
                    notes.notify(uid, ident)
            except HTTPException:
                core.work_retry(state.DB, ident, revision, clock.NOW)
    await asyncio.gather(*(daily(*row) for row in due))


async def watch():
    while True:
        try:
            await tick()
        except Exception:
            log.warning("Не удалось обновить рабочие записи")
        await clock.SLEEP(60)
