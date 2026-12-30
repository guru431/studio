"""HTTP-маршруты списка, создания, изменения и удаления диалогов."""
import card
import chat_projects
import chat_tables
import cleaner_client as cleaner
import cleaner_route
import clock
import connections
import mcp_client
import mcp_sections
import mcp_sources
import operations
import profiles
import protected_policy
import roles
import state
from studio_native import core, execute
from typing import Annotated, Any
from chat_context import _cancel, _stop_unstarted
from chat_core import (
    CalculationIn, ChatIn, ChatPatch, ChatsMoveIn, ModelParametersIn, _busy, _chat_row,
    _alive, _chat_streams,
)
from chat_limits import ALIVE_SEC, NO_EFFORT, NO_THINKING, PROTECTED_OUT, PROTECTED_WEB, SCAN_FAILED, STREAMS, SUGGESTIONS_MAX, log
from chat_records import (
    _chat_connection, _chat_pair, _chat_view, _thinking_mode,
)
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

router = APIRouter()


@router.get("/chats", response_model=dict[str, Any])
async def list_chats(request: Request):
    import chat_pending
    uid = request.state.user.id
    return core.dialog_visible_list(state.DB, uid, chat_projects, clock.NOW(), chat_pending.PENDING_TTL_SEC, _alive)


@router.post("/chats/check-table")
async def check_table(body: CalculationIn):
    try:
        return chat_tables.audit(**body.model_dump())
    except chat_tables.InputError as exc:
        raise HTTPException(422, {"code": "input", "message": str(exc)}) from None
    except (ValueError, RecursionError, chat_tables.csv.Error):
        raise HTTPException(422, {"code": "input", "message": "Проверьте имена столбцов, группы и условия отбора."}) from None


@router.post("/chats/model-parameters")
async def model_parameters(body: ModelParametersIn, request: Request):
    return await execute(core.chat_model_parameters(request.state.user.id, body, request))


@router.post("/chats", status_code=201)
async def create_chat(body: ChatIn, request: Request):
    return await execute(core.chat_new_dialog(request.state.user.id, body))


async def _mcp_prompts(uid: int, ids: list[int]) -> list[dict]:
    """Подсказки (`prompts`) серверов набора `ids` по порядку — из кэша каталогов (`mcp_sources.catalog`), холодный
    ждёт `mcp_sources.DEFAULT_WAIT_SEC`; не ответивший сервер пропускается."""
    return await execute(core.chat_prompt_catalog(uid, ids))


@router.get("/chats/suggestions")
async def suggestions(request: Request, connection_id: "int | None" = None, model: str = "", chat_id: str = "",
                      mcp_model_sid: "int | None" = None):
    """Подсказки пустого экрана (не больше SUGGESTIONS_MAX): профиль подключения (`profiles.suggestions_of`), затем
    `prompts` MCP диалога; новый диалог (`chat_id` пуст) — подключение `connection_id` и MCP по умолчанию.
    Подсказка MCP несёт `prompt` — её текст страница берёт POST /api/mcp/{sid}/prompt. `model` — пара чипа, профиль
    один на подключение."""
    return await execute(core.chat_suggestions(request.state.user.id, chat_id, connection_id, mcp_model_sid))


def _page(chat_id: str, limit: int, before: str | None, since: str | None):
    """Курсор — id вопроса. Время и rowid берём из того же диалога при каждом чтении."""
    page = core.dialog_page_rows(state.DB, chat_id, limit, before, since)
    if page is None:
        raise HTTPException(404, {"code": "gone", "message": "такого сообщения нет"})
    return page


# Только публичные поля, которые читает projectSources в session-sources.js.
SOURCE_FIELDS = {"search": ("query",), "page": ("url", "title"), "youtube": ("url", "title"),
                 "knowledge": ("sources",), "mcp": ("server", "tool")}


def _prior(chat_id, start):
    """Сводка ранних ходов для счётчиков, источников, ожидания сканов и согласия на передачу файлов."""
    import ocr
    return core.dialog_prior_summary(state.DB, chat_id, start, SOURCE_FIELDS, ocr.RUNNING)


@router.get("/chats/{chat_id}", response_model=dict[str, Any])
async def get_chat(chat_id: str, request: Request, limit: Annotated[int | None, Query(ge=1, le=100)] = None,
                   before: str | None = None, since: str | None = None):
    return await execute(core.chat_read_page(request.state.user.id, chat_id, request, (limit, before, since)))


def _with_variants(rows, atts, views, pending, file_step) -> list[dict]:
    """Шаги, файлы и актуальный текст ответа с вариантами в порядке диалога."""
    return core.dialog_message_batch(rows, atts, views, pending, file_step, STREAMS,
                                     (clock.NOW, ALIVE_SEC, SCAN_FAILED, card.info))


@router.patch("/chats/{chat_id}")
async def patch_chat(chat_id: str, body: ChatPatch, request: Request, cancel_pending: bool = False):
    return await execute(core.chat_edit_dialog(request.state.user.id, chat_id, body, request, cancel_pending))


@router.post("/chats/move")
async def move_chats(body: ChatsMoveIn, request: Request):
    """Свои диалоги (кроме корзины) с подключения `from_connection_id` (null — удалённого) — одним `UPDATE` на пару
    раздела «Чат» (`sections.resolve`: чужое и закрытое группами — 404, неотмеченная модель — 422). Диалог с MCP на
    модель без MCP (прямую или Cleaner) не переводится — как PATCH диалога: `kept` — их число."""
    uid = request.state.user.id
    conn, model = _chat_pair(uid, body.connection_id, body.model)
    result = core.dialog_move_chats(state.DB, uid, body.from_connection_id, conn, model,
                                     protected_policy.api_model_trusted, mcp_client.present)
    log.info("владелец %s: диалогов переведено %d, оставлено %d", uid, result["moved"], result["kept"])
    return result


@router.delete("/chats/{chat_id}", status_code=204)
async def delete_chat(chat_id: str, request: Request, empty: str = ""):
    """Диалог — в корзину (`deleted`, trash.py): идущие ответы останавливаются, строки и файлы остаются до `purge`.
    `?empty=1` — только диалог без сообщений, сразу окончательно (страница убирает созданный под первый ход, который
    не прошёл), иначе 409 `not_empty`."""
    await execute(core.chat_delete_dialog(request.state.user.id, chat_id, empty == "1"))
    return Response(status_code=204)


async def purge(user_id: int, item_id: str) -> None:
    """Окончательно: диалог, его сообщения и вложения, медиа диалога (каскадом); файл, на который ссылается другая
    запись истории, остаётся. Диалога уже нет — ничего."""
    await execute(core.chat_purge_dialog(user_id, item_id))
