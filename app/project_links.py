"""Live links to an owner's project file or folder. Recheck the audience and source on every request."""
import asyncio
import json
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

router = APIRouter(prefix="/api/my-files")
SELECT = ("SELECT l.*, f.name, f.project_id, f.media_id FROM project_links l JOIN users u ON u.id=l.user_id"
          " JOIN chat_project_files f ON f.id=l.item_id JOIN chat_projects p ON p.id=f.project_id"
           " WHERE p.user_id=u.id AND f.user_id=u.id AND u.disabled=0 AND l.expires>?"
           " AND (f.expires_at IS NULL OR f.expires_at>?1)")
AVAILABLE = " AND coalesce(l.remaining,1)>0"


class Link(BaseModel):
    item: str = Field(max_length=64)
    audience: Literal["public", "users", "selected"] = "users"
    logins: list[str] = Field(default_factory=list, max_length=50)
    hours: int = Field(default=24, ge=1, le=24*90)
    limit: int | None = Field(default=None, ge=1, le=10000)
    password: str = Field(default="", max_length=128)


def recipients(names):
    if names is None:
        return []
    ids = [r[0] for r in state.DB.execute("SELECT id FROM users WHERE disabled=0 AND casefold(login)"
                                         " IN (SELECT value FROM json_each(?))", (json.dumps(list(names)),))]
    if not ids or len(ids) != len(names):
        raise HTTPException(422, {"code": "users", "message": "проверьте логины получателей"})
    return ids


def url(request, token):
    return (auth.request_origin(request) or state.CFG.origin.rstrip("/")) + "/f#" + token


def entries(row):
    uid = row["user_id"]
    result = {}

    def add(item, prefix):
        if item["user_id"] != uid:
            return
        if item["media_id"]:
            if not files.protected_media(uid, item["media_id"]) and files._readable(uid, uid, item["media_id"]):
                result[item["id"]] = (prefix + item["name"], item["media_id"])
        else:
            for child in files._children(row["project_id"], item["id"]):
                add(child, prefix + (item["name"] + "/" if item["id"] != row["item_id"] else ""))
    add(files._entry(row["project_id"], row["item_id"]), "")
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
        names = {login.strip().casefold() for login in body.logins if login.strip()}
        email_accounts.limit_recipients(request, max(1, len(names)))
    password = await asyncio.to_thread(security.hash_password, body.password) if body.password else None
    auth.recheck(request)
    row = state.DB.execute("SELECT f.*, f.id AS item_id FROM chat_project_files f JOIN chat_projects p ON p.id=f.project_id"
                           " WHERE f.id=? AND f.user_id=? AND p.user_id=?", (body.item, uid, uid)).fetchone()
    if not row:
        raise my_files._gone()
    entries(row)
    now = clock.NOW()
    state.DB.execute("DELETE FROM project_links WHERE expires<=?", (now,))
    if state.DB.execute("SELECT count(*) FROM project_links WHERE user_id=? AND coalesce(remaining,1)>0", (uid,)).fetchone()[0] >= my_files.LINKS_MAX:
        raise HTTPException(409, {"code": "links", "message": "слишком много ссылок"})
    token, lid, expires = secrets.token_urlsafe(32), uuid.uuid4().hex, now + 3600 * body.hours
    state.DB.execute("INSERT INTO project_links(id,token_hash,token_enc,user_id,item_id,audience,recipients,password_hash,"
                     " remaining,created,expires) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (lid, security.digest(token), security.encrypt(token), uid, body.item, body.audience,
                      json.dumps(recipients(names)), password, body.limit, now, expires))
    security_log.record(uid, "file_link_create", digest=request.state.digest, ip=auth.client_ip(request))
    return {"id": lid, "url": url(request, token), "expires": expires}


def links(request):
    for row in state.DB.execute(SELECT + AVAILABLE + " AND l.user_id=? ORDER BY l.created DESC", (clock.NOW(), request.state.user.id)):
        try:
            address = url(request, security.decrypt(row["token_enc"]))
        except InvalidToken:
            address = None
        yield {"id": row["id"], "name": row["name"], "server": "Studio", "url": address, "expires": row["expires"],
               "remaining": row["remaining"], "audience": row["audience"], "created": row["created"]}


def live(request, *, token=None, lid=None, streaming=False):
    row = state.DB.execute(SELECT + ("" if streaming else AVAILABLE) + (" AND l.token_hash=?" if token is not None else " AND l.id=?"),
                           (clock.NOW(), security.digest(token) if token is not None else lid)).fetchone()
    if not row:
        raise my_files._gone()
    try:
        security.decrypt(row["token_enc"])
    except InvalidToken:
        raise my_files._gone() from None
    if row["audience"] != "public":
        session = auth._live(request.cookies.get(auth.COOKIE), renew=False)
        if not session or session[3] or not email_accounts.has_email(session[0].id):
            raise my_files._gone()
        if row["audience"] == "selected" and session[0].id not in json.loads(row["recipients"]):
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
            failures = state.DB.execute(
                "INSERT INTO project_link_failures(link_id,failures) VALUES(?,1) ON CONFLICT(link_id) DO UPDATE"
                " SET failures=failures+1 RETURNING failures", (lid,)).fetchone()[0]
            security_log.record(row["user_id"], "file_link_password_fail", ip=auth.client_ip(request))
            if failures >= chat_shares.FAILS_MAX:
                import push
                state.DB.execute("DELETE FROM project_links WHERE id=?", (lid,))
                security_log.record(row["user_id"], "file_link_revoke", ip=auth.client_ip(request))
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
    uid, pid = row["user_id"], row["project_id"]
    def entry(key):
        node = state.DB.execute("SELECT id,parent_id,name,media_id FROM chat_project_files"
                                " WHERE project_id=? AND user_id=? AND id=? AND (expires_at IS NULL OR expires_at>?)",
                                (pid, uid, key, clock.NOW())).fetchone()
        if not node:
            raise my_files._gone()
        return node

    node = entry(item)
    mid = node["media_id"]
    if not mid or files.protected_media(uid, mid) or not files._readable(uid, uid, mid):
        raise my_files._gone()
    parts = [node["name"]]
    while node["id"] != row["item_id"]:
        if not node["parent_id"] or len(parts) > files.DEPTH_MAX:
            raise my_files._gone()
        node = entry(node["parent_id"])
        if node["media_id"] is not None:
            raise my_files._gone()
        if node["id"] != row["item_id"]:
            parts.append(node["name"])
    return "/".join(reversed(parts)), mid


async def download(request, lid, item, session_digest=None):
    row = live(request, lid=lid)
    if row["audience"] != "public" and session_digest != security.digest(request.cookies.get(auth.COOKIE, "")):
        raise my_files._gone()
    choice = _choice(row, item)
    name, mid = choice
    def still_available():
        try:
            current = live(request, lid=lid, streaming=True)
            return _choice(current, item) == choice
        except HTTPException:
            return False

    response = await media.serve(row["user_id"], mid, request, filename=name.split("/")[-1], cache="no-store",
                                 live=still_available, attachment=True)
    row = live(request, lid=lid)
    if _choice(row, item) != choice:
        raise my_files._gone()
    if response.status_code in {200, 206} and row["remaining"] is not None:
        if not state.DB.execute("UPDATE project_links SET remaining=remaining-1 WHERE id=? AND remaining>0", (lid,)).rowcount:
            raise my_files._gone()
    response.headers.update(chat_shares.PUBLIC_HEADERS)
    response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response
