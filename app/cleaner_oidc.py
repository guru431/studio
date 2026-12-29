"""Вход в Cleaner через один заранее зарегистрированный OpenID Connect клиент."""
import hashlib
import hmac
from dataclasses import dataclass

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

@dataclass(frozen=True)
class Flow:
    state: str
    nonce: str
    challenge: str


def _settings() -> CleanerOidc | None:
    return state.CFG.cleaner_oidc


def _error(error: str, status: int = 400, **headers: str) -> JSONResponse:
    return JSONResponse({"error": error}, status_code=status, headers={**HEADERS, **headers})


def _b64(data: bytes) -> str:
    return core.url64(data)


def _kid(cfg: CleanerOidc) -> str:
    public = cfg.signing_key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return _b64(core.sha256_bytes(public))


def _client_binding(cfg: CleanerOidc) -> str:
    return security.digest("\0".join((cfg.issuer, cfg.redirect_uri, cfg.secret)))


def _issue_grant(session_digest: str, prefix: str, scope: str) -> tuple[CleanerOidc, str] | None:
    cfg = _settings()
    now = clock.NOW()
    if cfg is None:
        return None
    token = core.cleaner_grant(state.DB, session_digest, now, MANUAL_TOKEN_AGE, prefix, scope,
                               (lock_policy.locked, security.new_token, security.digest, lambda: _client_binding(cfg)))
    return (cfg, token) if token is not None else None


def workspace_access(session_digest: str) -> str | None:
    grant = _issue_grant(session_digest, WORKSPACE_TOKEN_PREFIX, "workspace-grant:")
    return grant[1] if grant else None


def manual_access(session_digest: str) -> str | None:
    """One use, only by the registered Cleaner on the manual API."""
    grant = _issue_grant(session_digest, MANUAL_TOKEN_PREFIX, "manual:")
    if grant is None:
        return None
    cfg, token = grant
    proof = hmac.new(cfg.secret.encode("ascii"), token.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{token}.{proof}"


def _id_token(cfg: CleanerOidc, source, nonce: str, access: str, now: int) -> str:
    signing = core.cleaner_signing_input(cfg, source, nonce, access, now, (_kid(cfg), CLIENT_ID, ID_TOKEN_AGE))
    signature = cfg.signing_key.sign(signing.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return f"{signing}.{_b64(signature)}"


@router.get("/.well-known/openid-configuration")
async def discovery():
    cfg = _settings()
    if cfg is None:
        return _error("not_configured", 404)
    return JSONResponse(core.oidc_metadata(cfg.issuer), headers=HEADERS)


@router.get("/oidc/jwks")
async def jwks():
    cfg = _settings()
    if cfg is None:
        return _error("not_configured", 404)
    numbers = cfg.signing_key.public_key().public_numbers()
    return JSONResponse(core.cleaner_jwks(numbers, _kid(cfg)), headers=HEADERS)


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
    response = RedirectResponse(target, status_code=303, headers=HEADERS)
    response.set_cookie(**cookie)
    return response


def _return(cfg: CleanerOidc, valid_state: str, *, resumed: bool = False, **params: str) -> Response:
    target = core.oidc_return(cfg.redirect_uri, valid_state, params, resumed)
    # При возврате от формы form-action ограничивает и цепочку редиректов.
    response = HTMLResponse(target, headers=HEADERS) if resumed else RedirectResponse(target, status_code=303, headers=HEADERS)
    response.delete_cookie(CONTINUATION, path="/", secure=True, httponly=True, samesite="lax")
    return response


def _authorize(cfg: CleanerOidc, request: Request, flow: Flow, *, resumed: bool = False,
               silent: bool = False):
    action, code = core.cleaner_login_action(
        state.DB, cfg, flow, request.cookies.get(auth.COOKIE), (resumed, silent, CODE_AGE),
        (auth.session_user, email_accounts.has_email, security.digest, lock_policy.locked),
        (clock.NOW, security.new_token, security.digest, _client_binding))
    if action == "login":
        return _continue_at(cfg, flow, "/login?continue=cleaner")
    if action == "unlock":
        target = "/#/cleaner?continue=cleaner"
        if resumed:
            return RedirectResponse(target, status_code=303, headers=HEADERS)
        return _continue_at(cfg, flow, target)
    if action is not None:
        return _return(cfg, flow.state, resumed=resumed, error=action)
    return _return(cfg, flow.state, resumed=resumed, code=code)


@router.get("/oidc/authorize")
async def authorize(request: Request):
    cfg = _settings()
    if cfg is None:
        return _error("not_configured", 404)
    valid_state, issue, flow, silent = core.cleaner_login_request(request, cfg, CLIENT_ID, Flow)
    if valid_state is None:
        return _error(issue)
    if issue is not None:
        return _return(cfg, valid_state, error=issue)
    return _authorize(cfg, request, flow, silent=silent)


@router.get(RESUME_PATH)
async def resume(request: Request):
    cfg, flow = _settings(), pending(request)
    if cfg is None or flow is None:
        return _error("invalid_request")
    return _authorize(cfg, request, flow, resumed=True)


def _authenticated(cfg: CleanerOidc, request: Request) -> bool:
    return core.cleaner_client_auth(request.headers, CLIENT_ID, cfg.secret, hmac.compare_digest)


def _exchange(cfg: CleanerOidc, code: str, verifier: str) -> dict | None:
    return core.cleaner_exchange(
        state.DB, code, verifier, clock.NOW(), ACCESS_TOKEN_AGE, cfg,
        (security.digest, _client_binding, hmac.compare_digest, lock_policy.locked, security.new_token, _id_token),
    )


@router.post("/oidc/token")
async def token(request: Request):
    cfg = _settings()
    if cfg is None:
        return _error("not_configured", 404)
    if not _authenticated(cfg, request):
        return _error("invalid_client", 401, **{"WWW-Authenticate": 'Basic realm="Cleaner"'})
    if not core.cleaner_accepts_body(request.headers, "application/x-www-form-urlencoded"):
        return _error("invalid_request")
    body = await auth.small_body(request, 2048)
    issue, result = core.cleaner_token_result(body, cfg, CLIENT_ID, _exchange)
    return _error(issue) if issue else JSONResponse(result, headers=HEADERS)


@router.api_route("/oidc/userinfo", methods=["GET", "POST"])
async def userinfo(request: Request):
    cfg = _settings()
    if cfg is None:
        return _error("not_configured", 404)
    subject = core.cleaner_user_subject(state.DB, cfg, request.headers, clock.NOW,
                                        (security.digest, _client_binding, lock_policy.locked))
    if subject is not None:
        return JSONResponse(subject, headers=HEADERS)
    return _error("invalid_token", 401, **{"WWW-Authenticate": 'Bearer error="invalid_token"'})


async def _redeem(request: Request, prefix: str, *, workspace: bool):
    cfg = _settings()
    if cfg is None:
        return _error("not_configured", 404)
    if not _authenticated(cfg, request):
        return _error("invalid_client", 401)
    if not core.cleaner_accepts_body(request.headers, "application/json"):
        return _error("invalid_request")
    body = await auth.small_body(request, 128)
    issue, profile = core.cleaner_redeem_ticket(
        state.DB, cfg, body, prefix, workspace, ACCESS_TOKEN_AGE,
        (clock.NOW, _client_binding, security.digest, lock_policy.locked, hmac.digest))
    if issue:
        return _error(issue, 401 if issue == "invalid_token" else 400)
    return JSONResponse(profile, headers=HEADERS)


@router.post("/oidc/workspace-token")
async def workspace_token(request: Request):
    return await _redeem(request, WORKSPACE_TOKEN_PREFIX, workspace=True)


@router.post("/oidc/manual-userinfo")
async def manual_userinfo(request: Request):
    return await _redeem(request, MANUAL_TOKEN_PREFIX, workspace=False)
