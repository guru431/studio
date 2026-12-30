"""Live links to an owner's project file or folder. Recheck the audience and source on every request."""
import secrets
from typing import Literal
import uuid

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

import auth
import chat_project_files as files
import clock
import email_accounts
import my_files
import security
import state
from studio_native import core, execute

router = APIRouter(prefix="/api/my-files")


class Link(BaseModel):
    item: str = Field(max_length=64)
    audience: Literal["public", "users", "selected"] = "users"
    logins: list[str] = Field(default_factory=list, max_length=50)
    hours: int = Field(default=24, ge=1, le=24*90)
    limit: int | None = Field(default=None, ge=1, le=10000)
    password: str = Field(default="", max_length=128)


def recipients(names):
    return core.project_link_users(state.DB, names, HTTPException)


def url(request, token):
    return core.project_link_url(request, token, auth.request_origin, state.CFG)


def entries(row):
    return core.shared_tree(row, files, my_files._gone)


@router.post("/project-links")
async def create(body: Link, request: Request):
    providers = security.digest, security.encrypt, secrets.token_urlsafe, uuid.uuid4
    return await execute(core.project_issue_link(body, request, providers))


def links(request):
    return core.folder_links(state.DB, request, clock.NOW(), url, security.decrypt, InvalidToken)


def live(request, *, token=None, lid=None, streaming=False):
    return core.project_link_live(state.DB, request, (token, lid), streaming, (security.digest, clock.NOW, my_files._gone),
                                  (security.decrypt, InvalidToken, auth, email_accounts.has_email))


async def verified(body, request):
    return await execute(core.project_verify_link(body, request))


def _choice(row, item):
    """Проверить только выбранный файл и его предков до корня ссылки, как в entries."""
    return core.project_link_selection(state.DB, row, item, clock.NOW, files, my_files._gone)


async def download(request, lid, item, session_digest=None):
    return await execute(core.project_download_link(request, lid, item, session_digest))
