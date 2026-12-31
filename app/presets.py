"""Именованные пресеты «Фото» и «Медиа» хранятся в таблице `presets` отдельно для каждой учётки и раздела.

Пресеты — настройки, а не история: «Удалить всю историю» их не трогает, удаление учётки уносит
каскадом. То же имя — замена прежнего пресета (тот же id). Только свои: чужой id — 404. Роутер
подключается раньше `images.router`: иначе `/api/images/presets` взял бы `GET /api/images/{id}`.
Журнал — только id: имена и промпты туда не пишутся.
"""
import logging
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

import clock
import forms
import state
from studio_native import core, execute

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/images/presets")

SECTION = "photo"
PRESETS_MAX = 50
# промпт — до 24000 знаков, а знак — до 4 байт UTF-8 и до 12 в JSON с `\uXXXX` (суррогатная пара)
BODY_MAX = 512 * 1024
INPUT = {"code": "input", "message": "имя пресета — от 1 до 60 знаков; проверьте модель, формат, seed, силу и промпт"}


class ParamsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: "str | None" = Field(default=None, max_length=200)
    connection_id: "int | None" = None
    size: "Literal['portrait', 'square', 'landscape'] | None" = None
    seed: "int | None" = Field(default=None, ge=0, le=2**32 - 1)
    strength: "float | None" = Field(default=None, ge=0.05, le=1)
    prompt: "str | None" = Field(default=None, max_length=24000)


class PresetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    params: ParamsIn


def items(uid, section):
    return core.provider_saved_presets(state.DB, uid, section)


def save(uid, section, name, values):
    # Без await от проверки до записи: предел и замена по имени не гоняются с другой вкладкой.
    return core.chat_preset_save(uid, section, name, values)


def remove(uid, section, preset_id):
    return core.chat_preset_remove(uid, section, preset_id)


@router.get("")
async def list_presets(request: Request):
    return {"items": items(request.state.user.id, SECTION)}


@router.post("", status_code=201)
async def save_preset(request: Request):
    return await execute(core.chat_preset_request(request))


@router.delete("/{preset_id}", status_code=204)
async def delete_preset(preset_id: str, request: Request):
    return remove(request.state.user.id, SECTION, preset_id)
