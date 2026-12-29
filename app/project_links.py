"""Live links to an owner's project file or folder. Recheck the audience and source on every request."""
import asyncio
import secrets
from typing import Literal
import uuid

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

import auth
import chat_project_files as files
import chat_shares
import clock
import email_accounts
import media
import my_files
import security
import security_log
import state
from studio_native import core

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
    return (auth.request_origin(request) or state.CFG.origin.rstrip("/")) + "/f#" + token


def entries(row):
    return core.shared_tree(row, files, my_files._gone)


@router.post("/project-links")
async def create(body: Link, request: Request):
    uid = request.state.user.id
    names = core.shared_audience(body, request, security.PASSWORD_MIN, email_accounts.limit_recipients, HTTPException)
    password = await asyncio.to_thread(security.hash_password, body.password) if body.password else None
    auth.recheck(request)
    return core.project_link_issued(state.DB, request, body, (uid, names, password),
                                    (entries, clock.NOW, my_files.LINKS_MAX, recipients),
                                    (security.digest, security.encrypt, secrets.token_urlsafe, uuid.uuid4),
                                    (HTTPException, my_files._gone, security_log.record, auth.client_ip, url))


def links(request):
    return core.folder_links(state.DB, request, clock.NOW(), url, security.decrypt, InvalidToken)


def live(request, *, token=None, lid=None, streaming=False):
    return core.project_link_live(state.DB, request, (token, lid), streaming, (security.digest, clock.NOW, my_files._gone),
                                  (security.decrypt, InvalidToken, auth, email_accounts.has_email))


async def verified(body, request):
    row = live(request, token=body.token)
    lid = core.shared_password(row, body, request, email_accounts, chat_shares, my_files._ip, HTTPException)
    valid = lid is None or await asyncio.to_thread(security.verify_password, body.password, row["password_hash"])
    import push
    return core.project_link_verified(state.DB, request, row, (lid, body.token, valid),
                                      (live, entries, my_files._gone), (email_accounts.refund, my_files._ip, auth.client_ip),
                                      (security_log.record, push.notify_later, chat_shares.FAILS_MAX, push.STUDIO))


def _choice(row, item):
    """Проверить только выбранный файл и его предков до корня ссылки, как в entries."""
    return core.project_link_selection(state.DB, row, item, clock.NOW, files, my_files._gone)


async def download(request, lid, item, session_digest=None):
    row = live(request, lid=lid)
    transfer = core.ProjectDownload(request, row, item, session_digest, auth.COOKIE,
                                    (security.digest, _choice, my_files._gone))

    def still_available():
        return transfer.available(state.DB, request, (live, _choice), HTTPException)

    response = await media.serve(row["user_id"], transfer.media, request, filename=transfer.filename, cache="no-store",
                                 live=still_available, attachment=True)
    return transfer.deliver(state.DB, request, response, (live, _choice), my_files._gone, chat_shares.PUBLIC_HEADERS)
