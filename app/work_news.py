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

import cleaner_route
import clock
import operations
import state
from studio_native import core, execute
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


parse = core.work_publication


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
    return await execute(core.work_research(body.query, request))


async def topic_stories(topic):
    return core.work_topic(await search_topic(topic), topic)


@router.get("/items/{ident}/digests")
async def digests(ident: str, request: Request):
    return {"items": core.work_digests(notes.store(request.state.user.id), ident)}


async def run(uid, ident, request=None):
    return await execute(core.work_digest(uid, ident, request))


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
            await execute(core.work_daily(uid, ident, revision))
    await asyncio.gather(*(daily(*row) for row in due))


async def watch():
    while True:
        try:
            await tick()
        except Exception:
            log.warning("Не удалось обновить рабочие записи")
        await clock.SLEEP(60)
