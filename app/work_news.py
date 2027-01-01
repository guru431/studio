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


allowed = core.work_require_web
next_time = core.work_next_review
parse = core.work_publication


async def source(url, topic):
    return await execute(core.web_source(url, topic, True))


class Topic(BaseModel):
    query: str = Field(min_length=1, max_length=web.QUERY_MAX)


async def search_topic(query):
    return await execute(core.work_search_topic(query))


@router.post("/research")
async def research(body: Topic, request: Request):
    return await execute(core.work_research(body.query, request))


async def topic_stories(topic):
    return await execute(core.work_topic_stories(topic))


@router.get("/items/{ident}/digests")
async def digests(ident: str, request: Request):
    return {"items": core.work_digests(notes.store(request.state.user.id), ident)}


async def run(uid, ident, request=None):
    return await execute(core.work_digest(uid, ident, request))


@router.post("/items/{ident}/refresh")
async def refresh(ident: str, request: Request):
    return await run(request.state.user.id, ident, request)


reminders = core.work_send_reminders


async def _daily(ident, uid, revision):
    with operations.bind(uid):
        await execute(core.work_daily(uid, ident, revision))


async def tick():
    await execute(core.work_tick())


async def watch():
    await execute(core.work_watch())
