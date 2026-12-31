"""Read-only reference services. Fixed origins, bounded responses, no saved operator token."""
import asyncio
from datetime import date, datetime
from types import SimpleNamespace

from defusedxml.ElementTree import fromstring
from fastapi import APIRouter, HTTPException, Request
import httpx
from pydantic import BaseModel, Field, SecretStr

import auth
import clock
import documents
import media
import file_tools
import library_search
import mts_tools
import office_tools
import office_preview
import reference_routes
import upstream
import web
from studio_native import core, execute

router = APIRouter(prefix="/api/my-files/tools")
MTS = "https://api.mts.ru/b2b/v1/"
SLOTS = asyncio.Semaphore(4)


class Query(BaseModel):
    query: str = Field("", max_length=2048)
    start: date | None = None
    end: date | None = None
    number: str = Field("", max_length=16000)
    page: int = Field(1, ge=1, le=1_000_000)
    page_size: int = Field(100, ge=1, le=1000)
    token: SecretStr | None = Field(default=None, max_length=8192)
    when: str = Field("", max_length=40)
    hours: int = Field(40, ge=5, le=40)
    excel: bool = False
    fallback: bool = False
    playlist: bool = False
    language: str = Field("", pattern=r"^([a-zA-Z]{2,3}(-[a-zA-Z0-9]{2,8}){0,3})?$")
    limit: int = Field(25, ge=1, le=25)
    category: str = Field("all", pattern="^(all|books|movies|series|audiobooks)$")
    catalogues: bool = False
    trackers: str = Field("", max_length=300)
    search_id: str = Field("", pattern="^([a-z0-9]{12})?$")
    row: int = Field(1, ge=1, le=25)
    book_format: str = Field("epub", pattern="^(epub|fb2|mobi|azw3|pdf|djvu|txt|doc|docx|rtf)$")


def error(message, status=422):
    raise HTTPException(status, {"code": "reference", "message": message})


async def fetch(url, params=None, *, body=None, auth=None, raw=False, limit=4 << 20, missing=None, headers=None):
    return await execute(core.reference_fetch(url, auth, (params, body, headers), raw, limit, missing))


def period(q):
    if not core.reference_period(q.start, q.end):
        error("Укажите период до года")


def relative_period(action, q, uid):
    try:
        core.reference_timespan(action, q, lambda: datetime.fromtimestamp(clock.NOW(), media.user_zone(uid)).date())
    except ValueError as exc:
        error(str(exc))


async def xml_days(q, urls):
    return await execute(core.reference_years(q, urls))


async def calendar(q):
    period(q)
    unavailable = (httpx.HTTPError, HTTPException, TimeoutError, ValueError, KeyError, TypeError)
    return await execute(core.reference_calendar_run(q, unavailable))


async def rates(q):
    if q.end:
        period(q)
    return await execute(core.reference_rates_run(q, fromstring))


def statement(data):
    return core.reference_statement(data, office_tools.spreadsheet, error)


async def mts(action, q, request):
    try:
        return await execute(core.reference_mobile_run(action, q, request, MTS))
    except upstream.UpstreamRefused:
        error("Адрес МТС отклонён сетевой политикой Studio", 403)


@router.post("/reference/{action}")
async def lookup(action: str, q: Query, request: Request):
    return await execute(core.reference_lookup(action, q, request))
