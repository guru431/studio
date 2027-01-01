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
from studio_native import core, execute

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


vision = core.cli_active_vision
settings = core.cli_current_settings
gateway = core.cli_gateway_allowed


async def save(request: Request):
    return await execute(core.cli_save_request(request))


allowed = core.cli_allowed
available = core.cli_available
require = core.cli_require
catalog = core.cli_current_catalog
info = core.cli_user_info
configure = core.cli_configure
finish = core.cli_finish
