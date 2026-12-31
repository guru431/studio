"""Роли диалога (спека 2026-11-21-studio-source-foundation-design, §3): именованный текст, который чат ставит в
системное сообщение («Роль в этом диалоге — …»).

Два уровня. Умолчания (`role_defaults`) ведёт администратор в панели; первый запуск службы копирует в них
встроенный набор `BUILTIN` (флаг `settings` `role_defaults_seeded`), дальше его правки и удаления не
возвращаются. Библиотека учётки (`chat_roles`) засевается умолчаниями языка страницы при первом чтении
(`users.roles_seeded`) — одной транзакцией и один раз: опустошённая библиотека снова не засевается, вернуть
умолчания — «Добавить умолчания» (`add_defaults`, недостающие по `origin`). Правка умолчаний меняет только
посев и «Добавить умолчания» — уже засеянные библиотеки остаются как были.

Роли — настройки, а не история: «Удалить всю историю» их не трогает, удаление учётки уносит каскадом, выгрузка
(`takeout`) их содержит. Только свои: чужой id — 404. Журнал — только id и числа: имена и тексты ролей туда не
пишутся.
"""
import logging
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints, ValidationError

import forms
import state
from studio_native import core, execute

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/roles")

MAX_ROLES = 50
NAME_MAX = 60
TEXT_MAX = 8000
LANGS = ("ru", "en")
SEEDED = "role_defaults_seeded"
# текст — до 8000 знаков, а знак — до 12 байт в JSON с `\uXXXX` (суррогатная пара)
BODY_MAX = 128 * 1024
INPUT = {"code": "input",
         "message": f"имя роли — от 1 до {NAME_MAX} знаков одной строкой, текст — от 1 до {TEXT_MAX} знаков"}
FULL = {"code": "roles", "message": f"не больше {MAX_ROLES} ролей — удалите ненужные"}
GONE = {"code": "gone", "message": "такой роли нет"}

Lang = Literal["ru", "en"]

#: встроенный набор: ключ (`role_defaults.builtin`), имя, текст — по языкам; порядок — порядок в библиотеке
BUILTIN = core.library_builtin_roles()


def _clean(text: str) -> str:
    return core.library_text(text, False)


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=NAME_MAX, pattern=r"^[^\r\n]*$"),
                 AfterValidator(_clean)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=TEXT_MAX),
                 AfterValidator(_clean)]


class RoleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name
    text: Text


class RolePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: "Name | None" = None
    text: "Text | None" = None


class DefaultIn(RoleIn):
    lang: Lang


async def read(request: Request, model: type[BaseModel]):
    """Тело с отказом словами раздела: разбор FastAPI ответил бы общим «неверные данные запроса»."""
    return await execute(core.chat_library_input(request, model, False))


# ---- умолчания -------------------------------------------------------------------

def seed_defaults() -> None:
    """Один раз на базу (при старте службы): встроенный набор — в умолчания администратора."""
    core.chat_library_seed(False)


def defaults(lang: "str | None" = None) -> list[dict]:
    return core.library_default_list(state.DB, lang, False)


def create_default(lang: str, name: str, text: str) -> dict:
    return core.chat_default_role(None, lang, name, text)


def update_default(did: int, name: "str | None", text: "str | None") -> dict:
    return core.chat_default_role(did, None, name, text)


def delete_default(did: int) -> None:
    core.chat_default_delete(did, False)


# ---- библиотека учётки -----------------------------------------------------------


def list_for(uid: int, lang: str) -> list[dict]:
    """Библиотека учётки; первое чтение засевает её умолчаниями языка `lang` — один раз."""
    return core.chat_role_list(uid, lang, False)


def get(uid: int, role_id: str) -> "dict | None":
    return core.library_account_role(state.DB, uid, role_id)


def create(uid: int, name: str, text: str) -> dict:
    return core.chat_role_save(uid, None, name, text)


def update(uid: int, role_id: str, name: "str | None", text: "str | None") -> dict:
    return core.chat_role_save(uid, role_id, name, text)


def delete(uid: int, role_id: str) -> None:
    """Диалоги с этой ролью остаются без роли (триггер `chat_roles_delete`)."""
    core.chat_library_delete(uid, role_id, False)


def add_defaults(uid: int, lang: str) -> list[dict]:
    """Недостающие умолчания языка — по `origin`: удалённые из библиотеки возвращаются, правленые не дублируются."""
    return core.chat_role_list(uid, lang, True)


# ---- API учётки ------------------------------------------------------------------

@router.get("")
async def list_roles(request: Request, lang: Lang = Query("ru")):
    return {"items": list_for(request.state.user.id, lang)}


@router.post("", status_code=201)
async def create_role(request: Request):
    body = await read(request, RoleIn)
    return create(request.state.user.id, body.name, body.text)


@router.post("/defaults")
async def add_default_roles(request: Request, lang: Lang = Query("ru")):
    return {"items": add_defaults(request.state.user.id, lang)}


@router.patch("/{role_id}")
async def patch_role(role_id: str, request: Request):
    body = await read(request, RolePatch)
    return update(request.state.user.id, role_id, body.name, body.text)


@router.delete("/{role_id}", status_code=204)
async def delete_role(role_id: str, request: Request):
    delete(request.state.user.id, role_id)
    return Response(status_code=204)
