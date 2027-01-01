"""Разделы студии (спека 2026-10-20-studio-sections-voice-design, раздел 6.1): у пользователя в
каждом разделе — свои подключения, отмеченные модели каждого и одна модель по умолчанию.

- Подключение — общий адрес с ключом (connections.py); раздел ссылается на него строкой
  `section_links` (отмеченные модели — JSON-список), умолчание раздела — `section_defaults`.
  Удалили подключение — его связи и умолчания уходят каскадом.
- Виды по разделам — `connections.KINDS`; каталог доступен по API, подписи и параметры модели
  сохраняются в подключении. Новые связи создаются без отмеченных моделей.
- Кто ходит: разделы SERVER_ONLY — только сервер и только к адресам из списка разрешённых; чат — как
  раньше (вне списка — браузер).
- После каждой правки умолчание приводится в порядок (`core.section_settle`: неверное — первая отмеченная
  модель первого подключения раздела или никакой), а прежние столбцы `connections.sections` и
  `users.default_*` — к связям (`core.section_legacy`): прежний код после отката `install.sh` видит те же
  подключения в чате, фото и видео и ту же модель чата.
- База — синхронно, с цикла событий; правка — одной транзакцией (`transaction`). Журнал — только id.
"""
import logging
from dataclasses import dataclass

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

import access
import cleaner_route
import clock
import connections
import model_options
import state
from state import transaction as transaction  # Общая точка входа для операций нескольких разделов.
from studio_native import core, execute

SECTIONS = ("chat", "photo", "video", "speech", "transcribe", "ocr", "translate", "dictation")   # порядок вкладок
NAMES = {"chat": "Проекты", "photo": "Фото", "video": "Видео", "speech": "Аудио", "transcribe": "Звук", "ocr": "Сканы",
         "translate": "Перевод", "dictation": "Голосовой ввод",
         "help": "Справка", "trash": "Корзина", "myfiles": "Мои файлы", "owui": "Open WebUI", "cleaner": "Очистка",
         "media": "Медиа"}
SERVER_ONLY = {"photo", "video", "transcribe", "ocr", "translate", "speech", "dictation"}
LEGACY = ("chat", "photo", "video")           # разделы прежнего столбца connections.sections
CLEANER = ("chat", "translate")               # разделы подключения Cleaner
MODEL_MAX = 200
MODELS_MAX = 200

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/sections")


@dataclass(frozen=True)
class Link:
    section: str
    connection: "connections.Connection"
    models: tuple[str, ...]


def _bad(code: str, message: str, status: int = 422) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


check_section = core.section_require_known
_rows = core.section_link_rows
links = core.section_user_links
sections_of = core.section_links_for
_default_row = core.section_default_row
default = core.section_user_default
is_local = core.section_local_model
transcript_local_models = core.section_local_transcripts
_snapshot = core.section_provider_snapshot
capabilities = core.section_capabilities

# Без явного выбора берём умолчание. При выборе модели без подключения
# сначала проверяем связь по умолчанию, затем остальные связи раздела.
resolve = core.section_resolve_model
unlisted = core.section_unlisted_message


# ---- правка ------------------------------------------------------------------------

_link_row = core.section_link_row
accepts = core.section_accepted_by
check_link = core.section_validate_link
link = core.section_add_link
unlink = core.section_remove_link
_clean = core.section_validate_models
set_models = core.section_set_models
set_default = core.section_set_default
set_sections = core.section_set_links
settle_all = core.section_fix_defaults
drop_cleaner_strays = core.section_cleaner_cleanup
adopt = core.section_adopt_links


# ---- API (профиль; панель администратора зовёт те же функции для `uid` пути) ----------

class LinkIn(BaseModel):
    connection_id: int


class ModelsIn(BaseModel):
    models: list[str] = Field(max_length=MODELS_MAX)


class ModelOptionsIn(BaseModel):
    model: str = Field(max_length=MODEL_MAX)
    options: model_options.Options | None


set_model_options = core.section_set_options


class DefaultIn(BaseModel):
    connection_id: int
    model: str = Field(max_length=MODEL_MAX)


catalog = core.section_model_catalog
discovered = core.section_discovered
_link_out = core.section_link_card
section_out = core.section_provider_card
all_out = core.section_cards


async def found(user_id: int | None, section: str, conn_id: int) -> dict:
    """Fetch the upstream model list using this connection's credentials."""
    return await execute(core.section_find_models(user_id, section, conn_id))


def _uid(request: Request) -> int:
    return request.state.user.id


@router.get("")
async def get_sections(request: Request):
    return all_out(_uid(request))


@router.post("/{section}/links")
async def add_link(section: str, body: LinkIn, request: Request):
    link(_uid(request), section, body.connection_id)
    return section_out(_uid(request), section)


@router.delete("/{section}/links/{conn_id}", status_code=204)
async def remove_link(section: str, conn_id: int, request: Request):
    unlink(_uid(request), section, conn_id)
    return Response(status_code=204)


@router.put("/{section}/links/{conn_id}")
async def put_models(section: str, conn_id: int, body: ModelsIn, request: Request):
    set_models(_uid(request), section, conn_id, body.models)
    return section_out(_uid(request), section)


@router.put("/{section}/links/{conn_id}/model-options")
async def put_model_options(section: str, conn_id: int, body: ModelOptionsIn, request: Request):
    set_model_options(_uid(request), section, conn_id, body)
    return section_out(_uid(request), section)


@router.put("/{section}/default")
async def put_default(section: str, body: DefaultIn, request: Request):
    set_default(_uid(request), section, body.connection_id, body.model)
    return section_out(_uid(request), section)


@router.get("/{section}/links/{conn_id}/found")
async def get_found(section: str, conn_id: int, request: Request):
    return await found(_uid(request), section, conn_id)
