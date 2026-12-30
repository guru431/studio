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
import state
import upstream
from studio_native import core, execute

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
    return core.cleaner_manual_active(state.DB, uid)


def _automatic_address() -> str:
    cfg = state.CFG.cleaner_oidc
    return urlsplit(cfg.redirect_uri)._replace(path="").geturl() if cfg else ""


def workspace_origin() -> str:
    return core.cleaner_workspace_address(state.CFG.cleaner_oidc, _automatic_address(), httpx.URL, upstream.is_allowed)


def _studio_token(request: Request, address: str) -> str:
    return core.cleaner_studio_token(request, address, _automatic_address(), upstream.is_allowed,
                                     cleaner_oidc.manual_access, cleaner_client.refused)


def _access_status(uid: int) -> dict:
    return core.cleaner_manual_info(_active(uid), _automatic_address(), upstream.is_allowed)


def _reference(uid: int, chat_id: str):
    return core.cleaner_manual_context(state.DB, uid, chat_id)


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
    conn = core.cleaner_connection(connections.Connection, uid, base_url, upstream.is_allowed(base_url))
    auth_message = ("Cleaner не подтвердил доступ через Studio"
                    if key.startswith(cleaner_oidc.MANUAL_TOKEN_PREFIX) else None)
    return await cleaner_client.call(conn, method, "/manual" + path, auth=f"Bearer {key}",
                                     auth_message=auth_message, preserve_missing=True, **kwargs)


def _credentials(request, uid):
    credentials = core.cleaner_manual_credentials(request, uid, _automatic_address(), (_studio_token, _active, _secret))
    if credentials is None:
        raise cleaner_client.refused("Подключите ручную очистку Cleaner в настройках")
    return credentials


async def _current_call(request: Request, method: str, path: str, *, chat_id=None, **kwargs) -> tuple[str, dict]:
    return await execute(core.cleaner_manual_request(request, chat_id, method, path, kwargs))


async def _chat(request: Request, chat_id: str, method: str, path: str = "", **kwargs) -> dict:
    _, result = await _current_call(request, method, path, chat_id=chat_id, **kwargs)
    return result


@router.get("/access")
async def access(request: Request):
    return _access_status(request.state.user.id)


@router.post("/workspace")
async def workspace(request: Request, response: Response):
    return core.cleaner_workspace_grant(workspace_origin(), request.state.digest, response.headers,
                                        cleaner_oidc.workspace_access, cleaner_client.refused)


@router.put("/access")
async def save_access(body: AccessIn, request: Request):
    return await execute(core.cleaner_save_access(request, request.state.user.id, body))


@router.get("/chats")
async def chats(request: Request, unified: bool = False):
    return await execute(core.cleaner_list_manual(request, request.state.user.id, unified))


@router.get("/history")
async def history(request: Request):
    _, result = await _current_call(request, "GET", "/history", timeout=httpx.Timeout(10, connect=3))
    return result


@router.get("/history/{chat_id}")
async def history_view(chat_id: _PathID, request: Request):
    address, result = await _current_call(request, "GET", f"/history/{chat_id}", timeout=httpx.Timeout(60, connect=5))
    return core.cleaner_manual_view(result, address, chat_id)


@router.post("/chats", status_code=201)
async def create(request: Request, dialog: NewDialog | None = None):
    return await execute(core.cleaner_create_manual(request, request.state.user.id, dialog, uuid.uuid4))


@router.get("/chats/{chat_id}")
async def view(chat_id: _PathID, request: Request):
    return await _chat(request, chat_id, "GET")


@router.delete("/chats/{chat_id}", status_code=204)
async def delete(chat_id: _PathID, request: Request, unified: bool = False):
    await execute(core.cleaner_delete_manual(request, request.state.user.id, chat_id, unified))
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
