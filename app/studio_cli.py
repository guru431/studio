"""Studio CLI. Администратор задаёт профиль, право на запросы модели живёт только на время хода."""
import secrets

import httpx
from cryptography.fernet import InvalidToken
from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

import cleaner_route
import clock
import db
import forms
import sections
import security
import state
import upstream
from studio_native import core

MODELS = {"model": "ANTHROPIC_MODEL", "small": "ANTHROPIC_SMALL_FAST_MODEL", "ccr": "CCR_CLAUDE_CODE_MODEL",
          "codexl": "CODEXL_CLAUDE_CODE_MODEL", **{k: f"ANTHROPIC_DEFAULT_{k.upper()}_MODEL"
                                                 for k in ("fable", "opus", "sonnet", "haiku")}}
EFFORTS = ("low", "medium", "high", "xhigh", "max")
FORBIDDEN = {"code": "studio_cli", "message": "Нет доступа к Studio CLI"}


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    enabled: bool = False
    api_url: str = Field("", max_length=2048)
    api_key: str = Field("", max_length=512, pattern=r"^[!-~]*$", exclude=True, repr=False)
    model: str = "qwen-flash-next"
    aliases: dict[str, str] = Field(default_factory=dict)
    context: int = Field(1048576, gt=0, le=999999999)
    output: int = Field(32768, gt=0, le=999999999)
    compact: int = Field(934000, gt=0, le=999999999)
    effort: str = "high"
    timeout_ms: int = Field(3000000, gt=0, le=999999999)
    disable_traffic: bool = True
    disable_telemetry: bool = True
    disable_cost_warnings: bool = True


class AdminConfig(Config):
    # null — выключено, "main" — основная модель, иначе отдельная модель того же шлюза.
    vision_model: str | None = None


def vision():
    return core.cli_vision_setting(state.DB)


def settings():
    return core.cli_admin_view(state.DB, AdminConfig, security.decrypt, InvalidToken, vision)


def _bad(message):
    raise HTTPException(422, {"code": "studio_cli", "message": message})


def gateway(url):
    return upstream.is_allowed(url) and not (cleaner_route.forced() and cleaner_route.is_external_url(url))


async def save(request: Request):
    raw = await forms.read_body(request, 16384)
    config, encrypted = core.cli_profile_input(raw, AdminConfig, httpx, gateway, (MODELS, EFFORTS),
                                               security.encrypt, HTTPException)
    with sections.transaction():
        if not core.cli_save_profile(state.DB, config, encrypted, db.STUDIO_CLI_GROUP_KEY):
            _bad("Введите ключ при первом включении или смене адреса шлюза")
    return settings()


def allowed(uid):
    return core.cli_access(state.DB, uid, uid, db.STUDIO_CLI_GROUP_KEY)


def available(uid, owner_id):
    return core.cli_access(state.DB, uid, owner_id, db.STUDIO_CLI_GROUP_KEY)


def require(uid, owner_id=None):
    if not available(uid, uid if owner_id is None else owner_id):
        raise HTTPException(403, FORBIDDEN)


def catalog():
    data = settings()
    return core.cli_catalog(data["model"], data["effort"], data["context"], EFFORTS)


def info(uid):
    return {"allowed": True} if allowed(uid) else None


def configure(uid, aid, op, args, *, android=False):
    core.cli_configure_request(state.DB, (uid, aid, op, android), args, (MODELS, EFFORTS),
                               (require, settings, secrets.token_hex, clock.NOW), (Config, gateway, HTTPException))


def finish(aid, turn, *, completed: tuple[str, str] | None = None):
    core.cli_close_turn(state.DB, aid, turn, completed, clock.NOW)
