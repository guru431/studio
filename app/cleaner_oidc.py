"""Вход в Cleaner через один заранее зарегистрированный OpenID Connect клиент."""
import hmac

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

import auth
import clock
import email_accounts
import lock_policy
import security
import state
from http_json import JSONResponse
from studio_native import core, execute
from config import CleanerOidc

router = APIRouter()
CLIENT_ID = "cleaner"
RESUME_PATH = "/oidc/resume"
LOGIN_NEXT = RESUME_PATH[1:]
CONTINUATION = "__Host-studio_oidc"
CONTINUATION_AGE = 600
CODE_AGE = 60
ID_TOKEN_AGE = 120
ACCESS_TOKEN_AGE = 12 * 3600
MANUAL_TOKEN_AGE = 60
MANUAL_TOKEN_PREFIX = "sm1_"
WORKSPACE_TOKEN_PREFIX = "sw1_"
HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache", "Referrer-Policy": "no-referrer"}

Flow = core.CleanerFlow


def _settings() -> CleanerOidc | None:
    return state.CFG.cleaner_oidc


def _error(error: str, status: int = 400, **headers: str) -> JSONResponse:
    return JSONResponse({"error": error}, status_code=status, headers={**HEADERS, **headers})


_issuer = core.CleanerIssuer(HEADERS, CONTINUATION, _error, JSONResponse, RedirectResponse, HTMLResponse)
_b64 = core.url64


def _kid(cfg: CleanerOidc) -> str:
    public = cfg.signing_key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return _b64(core.sha256_bytes(public))


_client_binding = core.cleaner_client_binding


_issue_grant = core.cleaner_issue_grant


def workspace_access(session_digest: str) -> str | None:
    return _issue_grant(session_digest, WORKSPACE_TOKEN_PREFIX, workspace=True)


def manual_access(session_digest: str) -> str | None:
    """One use, only by the registered Cleaner on the manual API."""
    return _issue_grant(session_digest, MANUAL_TOKEN_PREFIX, workspace=False)


def _id_token(cfg: CleanerOidc, source, nonce: str, access: str, now: int) -> str:
    signing = core.cleaner_signing_input(cfg, source, nonce, access, now, (_kid(cfg), CLIENT_ID, ID_TOKEN_AGE))
    signature = cfg.signing_key.sign(signing.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return f"{signing}.{_b64(signature)}"


@router.get("/.well-known/openid-configuration")
async def discovery():
    return _issuer.discovery(_settings(), core.oidc_metadata)


@router.get("/oidc/jwks")
async def jwks():
    return _issuer.jwks(_settings(), _kid)


pending = core.cleaner_pending_login


_continue_at = core.cleaner_resume_at


def _return(cfg: CleanerOidc, valid_state: str, *, resumed: bool = False, **params: str) -> Response:
    target = core.oidc_return(cfg.redirect_uri, valid_state, params, resumed)
    return _issuer.callback(target, resumed)


_authorize = core.cleaner_authorize_login


@router.get("/oidc/authorize")
async def authorize(request: Request):
    return _issuer.authorize(_settings(), request, CLIENT_ID, False, (Flow, pending, _return, _authorize))


@router.get(RESUME_PATH)
async def resume(request: Request):
    return _issuer.authorize(_settings(), request, CLIENT_ID, True, (Flow, pending, _return, _authorize))


_exchange = core.cleaner_exchange_code


@router.post("/oidc/token")
async def token(request: Request):
    return await execute(core.cleaner_token_response(request, _settings(), None))


@router.api_route("/oidc/userinfo", methods=["GET", "POST"])
async def userinfo(request: Request):
    return _issuer.userinfo(state.DB, _settings(), request.headers, clock.NOW,
                            (security.digest, _client_binding, lock_policy.locked))


async def _redeem(request: Request, prefix: str, *, workspace: bool):
    return await execute(core.cleaner_token_response(request, _settings(), (prefix, workspace)))


@router.post("/oidc/workspace-token")
async def workspace_token(request: Request):
    return await _redeem(request, WORKSPACE_TOKEN_PREFIX, workspace=True)


@router.post("/oidc/manual-userinfo")
async def manual_userinfo(request: Request):
    return await _redeem(request, MANUAL_TOKEN_PREFIX, workspace=False)
