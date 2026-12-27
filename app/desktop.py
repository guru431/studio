"""Рабочий стол: только ретрансляция своего открытого компьютера, без хранения данных.

Разрешение меняется исключительно локальным окном моста. Сервер не имеет операции
изменения выключателя и не сохраняет изображения, ввод, буфер или токен управления.
"""
from typing import Annotated, Literal, Union

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, field_validator

from claude_code import _BridgeJSON, _refuse, ask, own_agent, require_capability
from studio_native import core

router = APIRouter(prefix="/api/code/agents/{aid}/desktop", default_response_class=_BridgeJSON)
IMAGE_MAX = 700 * 1024  # символов base64, как в native-модуле; всегда один кадр на запрос
CLIPBOARD_MAX = 65536


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Control(Empty):
    control: str = Field(pattern=r"^[0-9a-f]{32}$")


class Frame(Control):
    monitor: StrictInt = Field(ge=0, lt=32)
    max_edge: StrictInt = Field(default=1600, ge=640, le=2560)


class Move(Empty):
    type: Literal["move"]
    monitor: StrictInt = Field(ge=0, lt=32)
    x: Union[StrictInt, StrictFloat] = Field(ge=0, le=1, allow_inf_nan=False)
    y: Union[StrictInt, StrictFloat] = Field(ge=0, le=1, allow_inf_nan=False)


class Button(Empty):
    type: Literal["button"]
    button: Literal["left", "right", "middle"]
    down: StrictBool


class Wheel(Empty):
    type: Literal["wheel"]
    dx: StrictInt = Field(ge=-1200, le=1200)
    dy: StrictInt = Field(ge=-1200, le=1200)


class Key(Empty):
    type: Literal["key"]
    code: str = Field(pattern=r"^[A-Za-z0-9]{2,24}$")
    down: StrictBool


class Text(Empty):
    type: Literal["text"]
    text: str = Field(min_length=1, max_length=4096, pattern=r"^[^\x00]*$")


class Tap(Empty):
    type: Literal["tap", "double_tap", "long_press"]
    x: StrictFloat = Field(ge=0, le=1, allow_inf_nan=False)
    y: StrictFloat = Field(ge=0, le=1, allow_inf_nan=False)


class Swipe(Tap):
    type: Literal["swipe"]
    x2: StrictFloat = Field(ge=0, le=1, allow_inf_nan=False)
    y2: StrictFloat = Field(ge=0, le=1, allow_inf_nan=False)
    duration_ms: StrictInt = Field(ge=50, le=2000)


class Navigation(Empty):
    type: Literal["back", "home", "recents", "takeover", "release"]


Event = Annotated[Union[Move, Button, Wheel, Key, Text, Tap, Swipe, Navigation], Field(discriminator="type")]


class Input(Control):
    events: list[Event] = Field(min_length=1, max_length=32)
    frame_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    orientation: Literal[0, 90, 180, 270] | None = None


class Clipboard(Control):
    text: str | None = Field(default=None, max_length=CLIPBOARD_MAX)

    @field_validator("text")
    @classmethod
    def without_nul(cls, value):
        if value is not None and "\x00" in value:
            raise ValueError("text")
        return value


async def call(request, aid, op, **values):
    agent = own_agent(request, aid)
    require_capability(aid, "desktop")
    if agent["platform"] == "android":
        if op == "clipboard" or values.get("monitor", 0) != 0:
            raise _refuse(409, "unsupported", "Недоступно на телефоне")
    return await ask(request, aid, "desktop_" + op, **values)


def checked(operation, *args):
    try:
        return operation(*args)
    except ValueError:
        raise _refuse(502, "bridge", "Агент прислал неверные данные рабочего стола") from None


@router.get("")
async def status(aid: int, request: Request):
    data = await call(request, aid, "status")
    return checked(core.desktop_status, data)


@router.post("/start")
async def start(aid: int, body: Empty, request: Request):
    data = await call(request, aid, "start")
    if data.get("waiting") is True and own_agent(request, aid)["platform"] == "android":
        return _BridgeJSON({"waiting": True}, status_code=202)
    result = checked(core.desktop_start, data)
    if "touch" in data and own_agent(request, aid)["platform"] == "android":
        result["touch"] = data["touch"] is True
    return result


@router.post("/frame")
async def frame(aid: int, body: Frame, request: Request):
    # Старые мосты принимают только control/monitor и сохраняют прежний предел 1600 px.
    data = await call(request, aid, "frame", **body.model_dump(exclude_defaults=True))
    android = own_agent(request, aid)["platform"] == "android"
    result = checked(core.desktop_frame, data, IMAGE_MAX, body.max_edge, body.monitor, android)
    return _BridgeJSON(result, headers={"Cache-Control": "no-store"})


@router.post("/input", status_code=204)
async def input_events(aid: int, body: Input, request: Request):
    android = own_agent(request, aid)["platform"] == "android"
    if android:
        require_capability(aid, "desktop_touch")
    data = body.model_dump(exclude_none=True)
    if not core.desktop_input(data, android):
        message = "Нужны один жест и версия кадра" if android else "Жесты доступны только на телефоне"
        raise _refuse(422, "invalid", message)
    await call(request, aid, "input", **data)
    return Response(status_code=204)


@router.post("/clipboard")
async def clipboard(aid: int, body: Clipboard, request: Request):
    data = await call(request, aid, "clipboard", **body.model_dump())
    return checked(core.desktop_clipboard, data, CLIPBOARD_MAX)


@router.post("/stop", status_code=204)
async def stop(aid: int, body: Control, request: Request):
    await call(request, aid, "stop", **body.model_dump())
    return Response(status_code=204)
