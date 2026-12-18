"""Manual transfers through Cleaner. Only references and encrypted credentials live in Studio."""
import uuid
from typing import Annotated, Literal
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

import auth
import cleaner_client
import cleaner_oidc
import clock
import connections
import operations
import security
import sections
import state
import upstream

router = APIRouter(prefix="/api/cleaner/manual")
_ID_RE = r"^[0-9a-f]{32}$"
_ID = Annotated[str, Field(pattern=_ID_RE)]
_PathID = Annotated[str, Path(pattern=_ID_RE)]
# Legacy manual contexts use the negative ID of their personal-key connection.
_STUDIO_CONNECTION = 0


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*")
    @classmethod
    def utf8(cls, value):
        if isinstance(value, str):
            try:
                value.encode("utf-8")
            except UnicodeError:
                raise ValueError("Invalid UTF-8 string") from None
        return value


class AccessIn(Body):
    base_url: str = Field(max_length=connections.URL_MAX)
    key: str = Field(default="", max_length=512)


class NewDialog(Body):
    title: str = Field(default="", max_length=200)


class TextIn(Body):
    text: str = Field(max_length=500_000)


class PromptIn(TextIn):
    previous: _ID | None
    transfer: _ID | None = None


class RuleIn(Body):
    action: Literal["mask", "unmask"]
    item_id: _ID
    value: str = Field(min_length=1, max_length=2000)
    type: Literal["TERM"] = "TERM"


class CopyIn(Body):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class CopyItemIn(CopyIn):
    transfer: _ID | None = None


class RestoreIn(TextIn):
    transfer: _ID | None = None


class EditIn(TextIn, CopyIn):
    pass


def _active(uid: int):
    return state.DB.execute("SELECT * FROM cleaner_manual_access WHERE user_id = ? AND active = 1", (uid,)).fetchone()


def _automatic_address() -> str:
    cfg = state.CFG.cleaner_oidc
    return urlsplit(cfg.redirect_uri)._replace(path="").geturl() if cfg else ""


def workspace_origin() -> str:
    cfg = state.CFG.cleaner_oidc
    address = _automatic_address()
    if not address or httpx.URL(address) == httpx.URL(cfg.issuer) or not upstream.is_allowed(address):
        return ""
    return address


def _studio_token(request: Request, address: str) -> str:
    if address != _automatic_address() or not upstream.is_allowed(address):
        raise cleaner_client.refused("Настройте доверенный адрес Cleaner для входа через Studio")
    token = cleaner_oidc.manual_access(request.state.digest)
    if token is None:
        raise cleaner_client.refused("Откройте сессию Studio заново", 401)
    return token


def _access_status(uid: int) -> dict:
    legacy = _active(uid)
    address = _automatic_address()
    if address:
        return {"configured": upstream.is_allowed(address), "base_url": address, "automatic": True,
                "legacy_base_url": legacy["base_url"] if legacy else ""}
    return {"configured": legacy is not None, "base_url": legacy["base_url"] if legacy else ""}


def _reference(uid: int, chat_id: str):
    return state.DB.execute("SELECT * FROM cleaner_contexts WHERE resource = 'manual' AND user_id = ? AND id = ?",
                            (uid, chat_id)).fetchone()


def _context(uid: int, chat_id: str):
    row = _reference(uid, chat_id)
    if row is None:
        raise HTTPException(404, {"code": "missing", "message": "Диалог не найден"})
    return row


def _secret(row) -> str:
    try:
        return security.decrypt(row["token_enc"])
    except (InvalidToken, ValueError):
        raise cleaner_client.refused("Введите личный ключ Cleaner заново") from None


async def _call(uid: int, base_url: str, key: str, method: str, path: str, **kwargs) -> dict:
    conn = connections.Connection(0, uid, "Cleaner", "openai", base_url, frozenset(),
                                  upstream.is_allowed(base_url), server_only=True, cleaner=True)
    auth_message = ("Cleaner не подтвердил доступ через Studio"
                    if key.startswith(cleaner_oidc.MANUAL_TOKEN_PREFIX) else None)
    return await cleaner_client.call(conn, method, "/manual" + path, auth=f"Bearer {key}",
                                     auth_message=auth_message, preserve_missing=True, **kwargs)


async def _current_call(request: Request, method: str, path: str, **kwargs) -> tuple[str, dict]:
    uid = request.state.user.id
    operations.check(uid)
    address = _automatic_address()
    access = None
    if address:
        token = _studio_token(request, address)
    else:
        access = _active(uid)
        if access is None:
            raise cleaner_client.refused("Подключите ручную очистку Cleaner в настройках")
        address, token = access["base_url"], _secret(access)
    result = await _call(uid, address, token, method, path, **kwargs)
    operations.check(uid)
    if access is not None and access != _active(uid):
        raise cleaner_client.refused("Подключение изменилось: проверьте запрос ещё раз")
    return address, result


async def _chat(request: Request, chat_id: str, method: str, path: str = "", **kwargs) -> dict:
    uid = request.state.user.id
    operations.check(uid)
    row = _reference(uid, chat_id)
    if row is None:
        if request.query_params.get("unified") != "1":
            _context(uid, chat_id)
        address, result = await _current_call(request, method, f"/chats/{chat_id}{path}", **kwargs)
        return result | {"url": f"{address}/chats/{chat_id}"} if method == "GET" else result
    address = row["base_url"]
    token = _studio_token(request, address) if row["connection_id"] == _STUDIO_CONNECTION else _secret(row)
    result = await _call(uid, address, token, method, f'/chats/{row["remote_id"]}{path}', **kwargs)
    operations.check(uid)
    _context(uid, chat_id)
    return result | {"url": f"{address}/chats/{row['remote_id']}"} if method == "GET" else result


@router.get("/access")
async def access(request: Request):
    return _access_status(request.state.user.id)


@router.post("/workspace")
async def workspace(request: Request, response: Response):
    address = workspace_origin()
    if not address:
        return {"url": ""}
    token = cleaner_oidc.workspace_access(request.state.digest)
    if token is None:
        raise cleaner_client.refused("Откройте сессию Studio заново", 401)
    response.headers["Cache-Control"] = "no-store"
    return {"url": f"{address}/studio/workspace", "grant": token}


@router.put("/access")
async def save_access(body: AccessIn, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    address = connections.check_base_url("openai", body.base_url)
    connections._check_cleaner("openai", address, [])
    address = str(httpx.URL(address)).rstrip("/")
    current = _active(uid)
    if body.key.strip() or current is None or current["base_url"] != address:
        key = connections.check_token(body.key)
    else:
        key = _secret(current)
    result = await _call(uid, address, key, "GET", "/access")
    auth.recheck(request)
    owner = result.get("owner")
    if not isinstance(owner, str) or not 0 < len(owner) <= 128:
        raise cleaner_client.refused("Cleaner вернул неверные данные учётки", 502)
    operations.check(uid)
    if current != _active(uid):
        raise cleaner_client.refused("Подключение изменилось: проверьте запрос ещё раз")
    encrypted = security.encrypt(key)
    with sections.transaction():
        state.DB.execute("UPDATE cleaner_manual_access SET active = 0 WHERE user_id = ? AND active = 1", (uid,))
        row = state.DB.execute(
            "INSERT INTO cleaner_manual_access(user_id, base_url, remote_owner, token_enc) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(user_id, base_url, remote_owner) DO UPDATE SET active = 1, token_enc = excluded.token_enc"
            " RETURNING id", (uid, address, owner, encrypted),
        ).fetchone()
        state.DB.execute("UPDATE cleaner_contexts SET token_enc = ?"
                         " WHERE user_id = ? AND resource = 'manual' AND connection_id = ?",
                         (encrypted, uid, -row["id"]))
    return _access_status(uid)


@router.get("/chats")
async def chats(request: Request, unified: bool = False):
    uid = request.state.user.id
    access = _access_status(uid)
    if unified:
        items = []
        if access["configured"]:
            _, result = await _current_call(request, "GET", "/chats", timeout=httpx.Timeout(10, connect=3))
            items = result.get("items", [])
        return {"items": items, "configured": access["configured"], "automatic": access.get("automatic", False),
                "workspace_origin": workspace_origin()}
    rows = state.DB.execute("SELECT id, created FROM cleaner_contexts WHERE resource = 'manual' AND user_id = ?"
                            " ORDER BY created DESC, id DESC", (uid,))
    return {"items": [dict(row) for row in rows], "configured": access["configured"],
            "automatic": access.get("automatic", False)}


@router.get("/history")
async def history(request: Request):
    _, result = await _current_call(request, "GET", "/history", timeout=httpx.Timeout(10, connect=3))
    return result


@router.get("/history/{chat_id}")
async def history_view(chat_id: _PathID, request: Request):
    address, result = await _current_call(request, "GET", f"/history/{chat_id}", timeout=httpx.Timeout(60, connect=5))
    return result | {"url": f"{address}/chats/{chat_id}"}


@router.post("/chats", status_code=201)
async def create(request: Request, dialog: NewDialog | None = None):
    uid = request.state.user.id
    operations.check(uid)
    identifier = uuid.uuid4().hex
    if dialog is not None:
        await _current_call(request, "PUT", "/chats", json={"id": identifier, "title": dialog.title})
        return {"id": identifier}
    created = clock.NOW()
    body = {"id": identifier}
    base_url = _automatic_address()
    if base_url:
        token = _studio_token(request, base_url)
        deletion = "sd1_" + security.new_token()
        encrypted = security.encrypt(deletion)
        body["cleanup_digest"] = security.digest(deletion)
        connection_id = _STUDIO_CONNECTION
    else:
        access = _active(uid)
        if access is None:
            raise cleaner_client.refused("Подключите ручную очистку Cleaner в настройках")
        token = _secret(access)
        base_url = access["base_url"]
        encrypted = access["token_enc"]
        connection_id = -access["id"]
    state.DB.execute("INSERT INTO cleaner_contexts(id, user_id, resource, item_id, connection_id, remote_id,"
                     " base_url, token_enc, created) VALUES (?, ?, 'manual', ?, ?, ?, ?, ?, ?)",
                     (identifier, uid, identifier, connection_id, identifier, base_url, encrypted, created))
    try:
        await _call(uid, base_url, token, "PUT", "/chats", json=body)
        operations.check(uid)
        _context(uid, identifier)
    except BaseException:
        state.DB.execute("DELETE FROM cleaner_contexts WHERE id = ?", (identifier,))
        # Deletion may have reached Cleaner before the create. Queue it again in case the PUT went through.
        state.DB.execute("INSERT OR IGNORE INTO cleaner_deletions(id, user_id, remote_id, base_url, token_enc, queued)"
                         " VALUES (?, ?, ?, ?, ?, ?)",
                         (identifier, uid, identifier, base_url, encrypted, created))
        raise
    return {"id": identifier}


@router.get("/chats/{chat_id}")
async def view(chat_id: _PathID, request: Request):
    return await _chat(request, chat_id, "GET")


@router.delete("/chats/{chat_id}", status_code=204)
async def delete(chat_id: _PathID, request: Request, unified: bool = False):
    uid = request.state.user.id
    if unified:
        await _chat(request, chat_id, "DELETE")
    else:
        _context(uid, chat_id)
    state.DB.execute("DELETE FROM cleaner_contexts WHERE resource = 'manual' AND id = ? AND user_id = ?", (chat_id, uid))
    return Response(status_code=204)


@router.post("/chats/{chat_id}/texts", status_code=202)
async def add_text(chat_id: _PathID, body: PromptIn, request: Request):
    return await _chat(request, chat_id, "POST", "/texts", json=body.model_dump(exclude_unset=True))


@router.patch("/chats/{chat_id}/items/{item_id}", status_code=204)
async def edit_text(chat_id: _PathID, item_id: _PathID, body: EditIn, request: Request):
    await _chat(request, chat_id, "PATCH", f"/items/{item_id}", json=body.model_dump())
    return Response(status_code=204)


@router.post("/chats/{chat_id}/items/{item_id}/copy")
async def copy_item(chat_id: _PathID, item_id: _PathID, body: CopyItemIn, request: Request):
    return await _chat(request, chat_id, "POST", f"/items/{item_id}/copy", json=body.model_dump(exclude_unset=True))


@router.post("/chats/{chat_id}/rules")
async def rule(chat_id: _PathID, body: RuleIn, request: Request):
    return await _chat(request, chat_id, "POST", "/rules", json=body.model_dump())


@router.post("/chats/{chat_id}/items/{item_id}/reviewed", status_code=204)
async def reviewed(chat_id: _PathID, item_id: _PathID, body: CopyIn, request: Request):
    await _chat(request, chat_id, "POST", f"/items/{item_id}/reviewed", json=body.model_dump())
    return Response(status_code=204)


@router.post("/chats/{chat_id}/refresh", status_code=204)
async def refresh(chat_id: _PathID, request: Request):
    await _chat(request, chat_id, "POST", "/refresh")
    return Response(status_code=204)


@router.post("/chats/{chat_id}/copy")
async def copy(chat_id: _PathID, body: CopyIn, request: Request):
    return await _chat(request, chat_id, "POST", "/copy", json=body.model_dump())


@router.post("/chats/{chat_id}/restore")
async def restore(chat_id: _PathID, body: RestoreIn, request: Request):
    return await _chat(request, chat_id, "POST", "/restore", json=body.model_dump(exclude_unset=True))


@router.delete("/chats/{chat_id}/transfer/{transfer}", status_code=204)
async def cancel(chat_id: _PathID, transfer: _PathID, request: Request):
    await _chat(request, chat_id, "DELETE", f"/transfer/{transfer}")
    return Response(status_code=204)
