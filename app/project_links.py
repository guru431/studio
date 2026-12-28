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
    ids = core.project_recipient_ids(state.DB, names)
    if ids is None:
        raise HTTPException(422, {"code": "users", "message": "проверьте логины получателей"})
    return ids


def url(request, token):
    return (auth.request_origin(request) or state.CFG.origin.rstrip("/")) + "/f#" + token


def entries(row):
    uid, pid = row["user_id"], row["project_id"]

    def visible(items):
        return core.project_visible_items(items, uid, files.protected_media, files._readable)

    root = files._entry(pid, row["item_id"])
    result = core.project_link_entries(visible([root]), lambda parent: visible(files._children(pid, parent)))
    if row["media_id"] and not result:
        raise my_files._gone()
    return result


@router.post("/project-links")
async def create(body: Link, request: Request):
    uid = request.state.user.id
    if body.password and len(body.password) < security.PASSWORD_MIN:
        raise HTTPException(422, {"code": "password", "message": "Пароль ссылки должен содержать не менее 8 символов"})
    names = None
    if body.audience == "selected":
        names = core.project_link_logins(body.logins)
        email_accounts.limit_recipients(request, max(1, len(names)))
    password = await asyncio.to_thread(security.hash_password, body.password) if body.password else None
    auth.recheck(request)
    try:
        issued = core.folder_issue(state.DB, uid, body, names, password,
                                   (entries, clock.NOW, my_files.LINKS_MAX, recipients),
                                   (security.digest, security.encrypt, secrets.token_urlsafe, uuid.uuid4))
    except ValueError as exc:
        if str(exc) != "links":
            raise
        raise HTTPException(409, {"code": "links", "message": "слишком много ссылок"}) from None
    if issued is None:
        raise my_files._gone()
    token, lid, expires = issued
    security_log.record(uid, "file_link_create", digest=request.state.digest, ip=auth.client_ip(request))
    return {"id": lid, "url": url(request, token), "expires": expires}


def links(request):
    return core.folder_links(state.DB, request, clock.NOW(), url, security.decrypt, InvalidToken)


def live(request, *, token=None, lid=None, streaming=False):
    digest = security.digest(token) if token is not None else None
    row = core.folder_live(state.DB, request, clock.NOW(), digest, lid, streaming,
                           (security.decrypt, InvalidToken, auth, email_accounts.has_email))
    if row is None:
        raise my_files._gone()
    return row


async def verified(body, request):
    row = live(request, token=body.token)
    if row["password_hash"]:
        if not body.password:
            email_accounts.refund("file_link", my_files._ip(request))
            raise HTTPException(403, {"code": "password", "message": "Нужен пароль ссылки"}, headers=chat_shares.PUBLIC_HEADERS)
        lid = row["id"]
        email_accounts.throttle("project-link-password", lid, chat_shares.PIN_FAILS, chat_shares.LOCK_SEC)
        if not await asyncio.to_thread(security.verify_password, body.password, row["password_hash"]):
            live(request, token=body.token)
            if core.delivery_password_failure(state.DB, row, request, auth.client_ip, security_log.record, chat_shares.FAILS_MAX):
                import push
                push.notify_later(row["user_id"], {"ru": "Файловая ссылка отозвана после неверных паролей",
                                                  "en": "File link revoked after incorrect passwords"},
                                  "settings/security", "file-" + lid, title=push.STUDIO)
            raise my_files._gone()
        email_accounts.refund("project-link-password", lid)
        row = live(request, token=body.token)
    items = entries(row)
    email_accounts.refund("file_link", my_files._ip(request))
    return row, items


def _choice(row, item):
    """Проверить только выбранный файл и его предков до корня ссылки, как в entries."""
    try:
        return core.project_link_choice(state.DB, row, item, clock.NOW, files.protected_media, files._readable,
                                        files.DEPTH_MAX)
    except ValueError:
        raise my_files._gone() from None


async def download(request, lid, item, session_digest=None):
    row = live(request, lid=lid)
    if row["audience"] != "public" and session_digest != security.digest(request.cookies.get(auth.COOKIE, "")):
        raise my_files._gone()
    choice = _choice(row, item)
    name, mid = choice
    def still_available():
        try:
            return core.folder_download_check(state.DB, request, lid, item, choice, None, (live, _choice))
        except HTTPException:
            return False

    response = await media.serve(row["user_id"], mid, request, filename=name.split("/")[-1], cache="no-store",
                                 live=still_available, attachment=True)
    if not core.folder_download_check(state.DB, request, lid, item, choice, response.status_code, (live, _choice)):
        raise my_files._gone()
    response.headers.update(chat_shares.PUBLIC_HEADERS)
    response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response
