"""HTTP-маршруты списка, создания, изменения и удаления диалогов."""
import asyncio
import auth
import card
import chat_projects
import chat_tables
import cleaner_client as cleaner
import cleaner_route
import clock
import connections
import knowledge
import mcp_client
import mcp_sections
import mcp_sources
import media
import model_options
import operations
import profiles
import protected_policy
import roles
import state
from studio_native import core
import uuid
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
    uid = request.state.user.id
    conn, model = _chat_pair(uid, body.connection_id, body.model)
    items = await connections.fetch_models(conn)
    wire = model_options.api_id(conn, "chat", model)
    parameters, probe = core.model_probe(items, wire)
    auth.recheck(request)
    _chat_pair(uid, body.connection_id, body.model)
    if not probe:
        return parameters
    parameters = await connections.gateway_model_parameters(conn, wire)
    auth.recheck(request)
    _chat_pair(uid, body.connection_id, body.model)
    return parameters


@router.post("/chats", status_code=201)
async def create_chat(body: ChatIn, request: Request):
    operations.check(request.state.user.id)
    user = request.state.user
    if body.mcp_model_sid is not None:
        await mcp_sections.check_chat_model(user.id, body.mcp_model_sid, body.model)
    chat_id = core.chat_create_record(state.DB, user.id, body, uuid.uuid4, clock.NOW)
    log.info("чат %s: создан", chat_id[:8])
    return await _chat_view(user.id, _chat_row(user.id, chat_id))


async def _mcp_prompts(uid: int, ids: list[int]) -> list[dict]:
    """Подсказки (`prompts`) серверов набора `ids` по порядку — из кэша каталогов (`mcp_sources.catalog`), холодный
    ждёт `mcp_sources.DEFAULT_WAIT_SEC`; не ответивший сервер пропускается."""
    items = core.mcp_enabled_sources(mcp_client.servers(uid, enabled_only=True), ids, None, None)

    async def one(item):
        session = mcp_client.Session(item, uid=uid)
        try:
            return (await mcp_sources.catalog(session, mcp_sources.DEFAULT_WAIT_SEC)).prompts
        except (HTTPException, TimeoutError):
            return []
        except Exception as exc:                     # сбой одного сервера не роняет подсказки; текст — никуда
            log.warning("mcp %d: подсказки не прочитаны (%s)", item["id"], type(exc).__name__)
            return []
        finally:
            await session.close()

    found = await asyncio.gather(*(one(item) for item in items))
    return core.mcp_suggestions(items, found)


@router.get("/chats/suggestions")
async def suggestions(request: Request, connection_id: "int | None" = None, model: str = "", chat_id: str = "",
                      mcp_model_sid: "int | None" = None):
    """Подсказки пустого экрана (не больше SUGGESTIONS_MAX): профиль подключения (`profiles.suggestions_of`), затем
    `prompts` MCP диалога; новый диалог (`chat_id` пуст) — подключение `connection_id` и MCP по умолчанию.
    Подсказка MCP несёт `prompt` — её текст страница берёт POST /api/mcp/{sid}/prompt. `model` — пара чипа, профиль
    один на подключение."""
    uid = request.state.user.id
    if chat_id:
        row = _chat_row(uid, chat_id)
        conn = _chat_connection(uid, row["connection_id"])
    else:
        row = {"mcp_ids": "[]", "mcp_off": "[]", "mcp_model_sid": mcp_model_sid}
        conn = _chat_connection(uid, connection_id)
    out = []
    if conn is None:
        _, model_tool = await mcp_sections.chat_source(uid, row["mcp_model_sid"])
        if not mcp_sections.chat_controls(model_tool)["mcp_ok"]:
            return out
    else:
        out = core.profile_suggestions(profiles.suggestions_of(conn))
    if len(out) < SUGGESTIONS_MAX:
        out += await _mcp_prompts(uid, mcp_sources.dialog_servers(uid, row, conn))
    return out[:SUGGESTIONS_MAX]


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
    import chat_info
    import chat_pending
    import mcp_files
    import ocr
    from my_files import stored_preview_kind

    uid = request.state.user.id
    row = _chat_row(uid, chat_id)
    if (before is not None and since is not None) or (limit is None and (before is not None or since is not None)):
        raise HTTPException(422, {"code": "invalid", "message": "неверная граница страницы"})
    if before is None:
        view = await _chat_view(uid, row)
        if row["mcp_model_sid"] is not None:
            auth.recheck(request)
            row = _chat_row(uid, chat_id)
    # Истечение паузы меняет шаг ответа в messages до чтения самой страницы.
    pending = chat_pending.open_views(chat_id)
    handlers = ocr.RUNNING, knowledge.big_attachments, stored_preview_kind
    page, rows, atts, views = core.dialog_page_files(state.DB, uid, row, (limit, before, since), (_page, _prior), handlers)
    servers = mcp_files.chat_result_servers(uid, row)
    def file_step(step):
        return mcp_files.chat_result(uid, row, step, servers=servers, with_previews=True)

    page["messages"] = _with_variants(rows, atts, views, pending, file_step)
    if before is not None:
        return page
    return core.dialog_page_view(page, row, view, mcp_files.media_of(chat_id),
                                 len(chat_info.file_items(uid, row, servers=servers)), knowledge.chat_kbs(uid, chat_id))


def _with_variants(rows, atts, views, pending, file_step) -> list[dict]:
    """Шаги, файлы и актуальный текст ответа с вариантами в порядке диалога."""
    return core.dialog_message_batch(rows, atts, views, pending, file_step, STREAMS,
                                     (clock.NOW, ALIVE_SEC, SCAN_FAILED, card.info))


@router.patch("/chats/{chat_id}")
async def patch_chat(chat_id: str, body: ChatPatch, request: Request, cancel_pending: bool = False):
    import chat_pending
    uid = request.state.user.id
    returning, prior, changes = core.chat_change_input(uid, chat_id, body)
    if returning:
        # Единственная операция, доступная и после потери права редактировать проект.
        if prior is not None:
            with state.transaction():
                core.chat_return_inbox(state.DB, uid, chat_id, prior, cancel_pending, chat_pending)
        return await _chat_view(uid, _chat_row(uid, chat_id))
    if body.mcp_model_sid is not None:
        await mcp_sections.check_chat_model(uid, body.mcp_model_sid, body.model)
    target = core.chat_change_target(uid, chat_id, body, prior, changes)
    sid = target[3]
    if sid is not None:
        choice = await mcp_sections.chat_source(uid, sid)
        auth.recheck(request)
    else:
        choice = None, None
    row = core.chat_apply_changes(state.DB, uid, body, changes, target, choice, chat_pending)
    return await _chat_view(uid, row)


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
    uid = request.state.user.id
    _chat_row(uid, chat_id)
    if empty == "1":                                 # проверка и удаление — без await между ними: ход не вклинится
        if core.dialog_remove_empty(state.DB, chat_id) != 1:
            raise HTTPException(409, {"code": "not_empty", "message": "в диалоге уже есть сообщения"})
        cleaner.forget(uid, chat_id)
        log.info("чат %s: удалён пустым", chat_id[:8])
        return Response(status_code=204)
    # сначала метка: новый ход, push и «В работе» диалог уже не видят; потом остановка идущих
    core.dialog_mark_deleted(state.DB, clock.NOW(), chat_id, uid)
    cleaner.forget(uid, chat_id)
    _stop_unstarted({chat_id})                       # ход, дочитав фото, модель уже не зовёт
    await _cancel(_chat_streams(chat_id))
    log.info("чат %s: в корзине", chat_id[:8])
    return Response(status_code=204)


async def purge(user_id: int, item_id: str) -> None:
    """Окончательно: диалог, его сообщения и вложения, медиа диалога (каскадом); файл, на который ссылается другая
    запись истории, остаётся. Диалога уже нет — ничего."""
    if core.dialog_owned(state.DB, item_id, user_id) is None:
        return
    cleaner.forget(user_id, item_id)
    _stop_unstarted({item_id})
    await _cancel(_chat_streams(item_id))
    media_ids = core.dialog_purge_media(state.DB, user_id, item_id)
    for media_id in media_ids:
        if not media.referenced(user_id, media_id):
            await media.delete_async(user_id, media_id)
    log.info("чат %s: удалён", item_id[:8])
