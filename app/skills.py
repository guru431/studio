"""Навыки (спека 2026-11-25-studio-skills-status-local-models, п. 1, 4–6): именованный текст, который человек
вызывает через «/», а Studio подставляет в сообщение. Строение — как у ролей (`roles.py`).

Два уровня. Умолчания (`skill_defaults`) ведёт администратор в панели; первый запуск службы копирует в них
встроенный набор `BUILTIN` (версия в `settings` под ключом `skill_defaults_seeded`), дальше его правки и удаления не
возвращаются. Библиотека учётки (`skills`) засевается умолчаниями языка страницы при первом чтении
(`users.skills_seeded`) — одной транзакцией и один раз: опустошённая библиотека снова не засевается, вернуть
умолчания — «Добавить умолчания» (`add_defaults`, недостающие по `origin`).

Быстрые действия «Агентов» стали навыками с отметкой `quick` («кнопкой в пустом чате»). Свой список учётки
(`users.code_quick_actions` не NULL) посев переносит в библиотеку по порядку. Прежние наборы из трёх и шести
кнопок дополняются новыми действиями. Удалённые старые кнопки не возвращаются. Сам `users.code_quick_actions` не меняется:
его читает прежний код после отката.

Навыки — настройки, а не история: «Удалить всю историю» их не трогает, удаление учётки уносит каскадом, выгрузка
(`takeout`) их содержит. Только свои: чужой id — 404; администратор видит только умолчания. Журнал — только id и
числа: имена, описания и тексты навыков туда не пишутся.
"""
import logging
import re
import uuid
from collections import namedtuple
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictStr, StringConstraints, ValidationError

import clock
import code_actions
import forms
import sections
import state
from studio_native import core

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/skills")

NAME_MAX = 80
DESCRIPTION_MAX = 200
TEXT_MAX = 100_000
MAX_SKILLS = 100
LANGS = ("ru", "en")
SEEDED = "skill_defaults_seeded"
# текст — до 100 000 знаков, а знак — до 12 байт в JSON с `\uXXXX` (суррогатная пара)
BODY_MAX = 1536 * 1024
#: ключ встроенного навыка — имя папки и поле `name` файла `SKILL.md` в проекте («Агенты»)
KEY = re.compile(r"[a-z][a-z0-9-]{0,39}")
INPUT = {"code": "input",
         "message": f"имя навыка — от 1 до {NAME_MAX} знаков одной строкой, описание — до {DESCRIPTION_MAX},"
                    f" текст — от 1 до {TEXT_MAX} знаков"}
FULL = {"code": "skills", "message": f"не больше {MAX_SKILLS} навыков — удалите ненужные"}
GONE = {"code": "gone", "message": "такого навыка нет"}
ORDER = {"code": "order", "message": "список навыков изменился — обновите страницу"}

Lang = Literal["ru", "en"]
Scope = Literal["chat", "agents", "both"]
#: фильтр списка: навыки области и навыки «Чат и Агенты»
SCOPES = {"chat": ("chat", "both"), "agents": ("agents", "both")}

Builtin = namedtuple("Builtin", "key name description text scope quick parts")

#: Встроенный набор по языкам и порядок добавления быстрых действий в библиотеку.
BUILTIN, QUICK_KEYS, _BUTTON_BATCHES = core.library_builtin_skills(Builtin)


def _clean(text: str) -> str:
    return core.library_text(text, False)


def _text(text: str) -> str:
    """Текст — как введён (быстрое действие уходит в чат слово в слово), но не пустой."""
    return core.library_text(text, True)


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=NAME_MAX, pattern=r"^[^\r\n]*$"),
                 AfterValidator(_clean)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=DESCRIPTION_MAX, pattern=r"^[^\r\n]*$"),
                        AfterValidator(_clean)]
Text = Annotated[str, StringConstraints(min_length=1, max_length=TEXT_MAX), AfterValidator(_text)]


class SkillIn(BaseModel):
    """Навык целиком: PUT заменяет все поля, неприсланные — умолчаниями модели."""
    model_config = ConfigDict(extra="forbid")
    name: Name
    description: Description = ""
    text: Text
    scope: Scope
    quick: bool = False
    parts: bool = False


class DefaultIn(SkillIn):
    lang: Lang


class OrderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[StrictStr] = Field(max_length=MAX_SKILLS)


async def read(request: Request, model: type[BaseModel]):
    """Тело с отказом словами раздела: разбор FastAPI ответил бы общим «неверные данные запроса»."""
    try:
        return model.model_validate_json(await forms.read_body(request, BODY_MAX))
    except ValidationError:
        raise HTTPException(422, INPUT) from None


# ---- умолчания -------------------------------------------------------------------

def seed_defaults() -> None:
    """Новая база получает весь набор. При обновлении добавляем только новые для этой версии кнопки."""
    with sections.transaction():
        added = core.library_seed_skills(state.DB, SEEDED, (LANGS, BUILTIN, Builtin), _BUTTON_BATCHES, MAX_SKILLS,
                                         lambda: uuid.uuid4().hex, clock.NOW)
    if added is not None:
        log.info("навыки: добавлено умолчаний %d", added)


def defaults(lang: "str | None" = None) -> list[dict]:
    return core.library_default_list(state.DB, lang, True)


def _default(did: int):
    row = core.library_default_skill(state.DB, did)
    if row is None:
        raise HTTPException(404, GONE)
    return row


def create_default(body: DefaultIn) -> dict:
    with sections.transaction():
        did = core.library_insert_skill(state.DB, None, body, MAX_SKILLS, None, None)
        if did is None:
            raise HTTPException(422, FULL)
    log.info("умолчание навыка %d создано", did)
    return core.skill_rows([_default(did)], True, True)[0]


def update_default(did: int, body: SkillIn) -> dict:
    _default(did)
    core.library_edit_skill(state.DB, body, did, None, None)
    log.info("умолчание навыка %d изменено", did)
    return core.skill_rows([_default(did)], True, True)[0]


def delete_default(did: int) -> None:
    if not core.library_remove_skill_default(state.DB, did):
        raise HTTPException(404, GONE)
    log.info("умолчание навыка %d удалено", did)


# ---- библиотека учётки -----------------------------------------------------------

def _ensure_seeded(uid: int, lang: str, *, refill=False) -> None:
    """При первом чтении переносим быстрые действия. При явном пополнении учитываем уже добавленные умолчания."""
    legacy = code_actions.for_account, code_actions.DEFAULTS, _BUTTON_BATCHES
    with sections.transaction():
        result = core.library_install_skills(state.DB, uid, lang, refill, legacy, MAX_SKILLS,
                                             (lambda: uuid.uuid4().hex, clock.NOW))
    if result is not None:
        added, moved = result
        if moved is None:
            log.info("навыки учётки %d: добавлено умолчаний %d", uid, added)
        else:
            log.info("навыки учётки %d: засеяно %d, из них быстрых действий %d", uid, added, moved)


def list_for(uid: int, lang: str, scope: "str | None" = None) -> list[dict]:
    """Библиотека учётки без текстов; первое чтение засевает её умолчаниями языка `lang` — один раз."""
    _ensure_seeded(uid, lang)
    return core.library_account_skills(state.DB, uid, scope, SCOPES)


def get(uid: int, skill_id: str) -> dict:
    item = core.library_account_skill(state.DB, uid, skill_id)
    if item is None:
        raise HTTPException(404, GONE)
    return item


def create(uid: int, body: SkillIn, lang: str = "ru") -> dict:
    with sections.transaction(immediate=True):
        _ensure_seeded(uid, lang)
        skill_id = core.library_insert_skill(state.DB, uid, body, MAX_SKILLS, lambda: uuid.uuid4().hex, clock.NOW)
        if skill_id is None:
            raise HTTPException(422, FULL)
    log.info("навык %s создан", skill_id[:8])
    return get(uid, skill_id)


def replace(uid: int, skill_id: str, body: SkillIn) -> dict:
    skill = core.dialog_update_skill(state.DB, uid, skill_id, body, clock.NOW)
    if skill is None:
        raise HTTPException(404, GONE)
    log.info("навык %s изменён", skill_id[:8])
    return skill


def reorder(uid: int, ids: list[str], lang: str = "ru") -> list[dict]:
    """Новый порядок — перестановка всех своих id; иначе (список изменился в другой вкладке, чужой id) — 409."""
    _ensure_seeded(uid, lang)
    with sections.transaction():
        if not core.library_apply_order(state.DB, uid, ids):
            raise HTTPException(409, ORDER)
    log.info("навыки учётки %d: порядок изменён, %d", uid, len(ids))
    return core.library_account_skills(state.DB, uid, None, SCOPES)


def delete(uid: int, skill_id: str) -> None:
    if not core.library_remove_skill(state.DB, skill_id, uid):
        raise HTTPException(404, GONE)
    log.info("навык %s удалён", skill_id[:8])


def add_defaults(uid: int, lang: str) -> list[dict]:
    """Недостающие умолчания языка (и быстрые) — по `origin`: удалённые возвращаются, правленые не дублируются.
    Незасеянная библиотека засевается, как при первом чтении."""
    _ensure_seeded(uid, lang, refill=True)
    return core.library_account_skills(state.DB, uid, None, SCOPES)


# ---- API учётки ------------------------------------------------------------------

@router.get("")
async def list_skills(request: Request, scope: "Literal['chat', 'agents'] | None" = Query(None),
                      lang: Lang = Query("ru")):
    return {"items": list_for(request.state.user.id, lang, scope)}


@router.post("", status_code=201)
async def create_skill(request: Request, lang: Lang = Query("ru")):
    return create(request.state.user.id, await read(request, SkillIn), lang)


@router.put("/order")
async def order_skills(request: Request, lang: Lang = Query("ru")):
    body = await read(request, OrderIn)
    return {"items": reorder(request.state.user.id, body.ids, lang)}


@router.post("/defaults")
async def add_default_skills(request: Request, lang: Lang = Query("ru")):
    return {"items": add_defaults(request.state.user.id, lang)}


@router.get("/{skill_id}")
async def get_skill(skill_id: str, request: Request):
    return get(request.state.user.id, skill_id)


@router.put("/{skill_id}")
async def put_skill(skill_id: str, request: Request):
    body = await read(request, SkillIn)
    return replace(request.state.user.id, skill_id, body)


@router.delete("/{skill_id}", status_code=204)
async def delete_skill(skill_id: str, request: Request):
    delete(request.state.user.id, skill_id)
    return Response(status_code=204)
