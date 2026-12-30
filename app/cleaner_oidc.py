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
from studio_native import core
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


def _issue_grant(session_digest: str, prefix: str, *, workspace: bool) -> str | None:
    cfg = _settings()
    callbacks = lock_policy.locked, security.new_token, security.digest, lambda: _client_binding(cfg)
    return core.cleaner_access_grant(state.DB, cfg, session_digest, clock.NOW(),
                                     (prefix, workspace, MANUAL_TOKEN_AGE), callbacks, hmac.digest)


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


def pending(request: Request) -> Flow | None:
    cfg = _settings()
    token = request.cookies.get(CONTINUATION, "")
    try:
        return core.cleaner_pending_flow(cfg, token, CONTINUATION_AGE, clock.NOW, state.CFG.data_key, (Fernet, Flow))
    except (InvalidToken, UnicodeError, ValueError, TypeError):
        return None


def _continue_at(cfg: CleanerOidc, flow: Flow, target: str) -> RedirectResponse:
    cookie = core.cleaner_continuation_cookie(cfg, flow, Fernet(state.CFG.data_key), clock.NOW,
                                              CONTINUATION, CONTINUATION_AGE)
    return _issuer.continuation(target, cookie)


def _return(cfg: CleanerOidc, valid_state: str, *, resumed: bool = False, **params: str) -> Response:
    target = core.oidc_return(cfg.redirect_uri, valid_state, params, resumed)
    return _issuer.callback(target, resumed)


def _authorize(cfg: CleanerOidc, request: Request, flow: Flow, *, resumed: bool = False,
               silent: bool = False):
    issue = clock.NOW, security.new_token, security.digest, _client_binding
    return core.cleaner_login_response(
        state.DB, cfg, flow, request.cookies.get(auth.COOKIE), (resumed, silent, CODE_AGE),
        (auth.session_user, email_accounts.has_email, security.digest, lock_policy.locked),
        (issue, (_continue_at, _return, RedirectResponse, HEADERS)))


@router.get("/oidc/authorize")
async def authorize(request: Request):
    return _issuer.authorize(_settings(), request, CLIENT_ID, False, (Flow, pending, _return, _authorize))


@router.get(RESUME_PATH)
async def resume(request: Request):
    return _issuer.authorize(_settings(), request, CLIENT_ID, True, (Flow, pending, _return, _authorize))


def _exchange(cfg: CleanerOidc, code: str, verifier: str) -> dict | None:
    return core.cleaner_exchange(
        state.DB, code, verifier, clock.NOW(), ACCESS_TOKEN_AGE, cfg,
        (security.digest, _client_binding, hmac.compare_digest, lock_policy.locked, security.new_token, _id_token),
    )


@router.post("/oidc/token")
async def token(request: Request):
    cfg = _settings()
    denial = core.cleaner_token_guard(cfg, request.headers, CLIENT_ID, True, hmac.compare_digest, _error)
    if denial is not None:
        return denial
    body = await auth.small_body(request, 2048)
    return _issuer.result(*core.cleaner_token_result(body, cfg, CLIENT_ID, _exchange))


@router.api_route("/oidc/userinfo", methods=["GET", "POST"])
async def userinfo(request: Request):
    return _issuer.userinfo(state.DB, _settings(), request.headers, clock.NOW,
                            (security.digest, _client_binding, lock_policy.locked))


async def _redeem(request: Request, prefix: str, *, workspace: bool):
    cfg = _settings()
    denial = core.cleaner_token_guard(cfg, request.headers, CLIENT_ID, False, hmac.compare_digest, _error)
    if denial is not None:
        return denial
    body = await auth.small_body(request, 128)
    issue, profile = core.cleaner_redeem_ticket(
        state.DB, cfg, body, prefix, workspace, ACCESS_TOKEN_AGE,
        (clock.NOW, _client_binding, security.digest, lock_policy.locked, hmac.digest))
    return _issuer.result(issue, profile)


@router.post("/oidc/workspace-token")
async def workspace_token(request: Request):
    return await _redeem(request, WORKSPACE_TOKEN_PREFIX, workspace=True)


@router.post("/oidc/manual-userinfo")
async def manual_userinfo(request: Request):
    return await _redeem(request, MANUAL_TOKEN_PREFIX, workspace=False)
