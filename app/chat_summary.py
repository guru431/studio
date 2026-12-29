"""Оценка контекста и пересказ диалога."""
import auth
import chat_context
import chat_core
import chat_limits
import chat_records
import chat_skills
import chat_stream
import chat_summary_plan
import chat_system
import clock
import connections
import knowledge
import mcp_client
import mcp_sections
import operations
import profiles
import sections
import state
from fastapi import HTTPException, Request
from studio_native import core


async def _estimated(uid: int, row, body: "chat_core.EstimateIn") -> dict:
    """Тело маршрута `estimate`: {"tokens", "limit"} для диалога `row` (его же отдаёт `compact_chat`)."""
    conn = chat_records._chat_connection(uid, row["connection_id"])
    model = row["model"] or ""
    # уже отправленное или удалённое вложение (поле ещё не перерисовано) не считается, а не 404: оценка — подсказка;
    # скан, что ещё распознаётся, ходу пока не даст текста
    atts = core.dialog_estimate_uploads(state.DB, uid, body.attachment_ids)
    limit = await chat_context.model_window(conn, model) if conn is not None else None
    if row["mcp_model_sid"] is not None:
        limit = await mcp_sections.chat_model_window(uid, row["mcp_model_sid"], model)
    rate = chat_core.ratio(conn, model)
    specs = await chat_context._turn_specs(uid, row, conn, model, body.text, atts) if conn is not None and conn.proxied and not conn.cleaner else []
    settings = profiles.DEFAULT_MAX_IMAGES, chat_limits.EXCERPT_GUESS
    return core.dialog_estimate_context(
        (uid, row, body, atts), (conn, model), (limit, rate, specs), settings,
        (chat_core, chat_context, knowledge, chat_skills), (chat_system.base, chat_core._role, chat_core._max_images))


NO_COMPACT = {"code": "no_compact", "message": "сжатие истории — для моделей через сервер Studio или MCP"}
NOTHING_TO_COMPACT = "пересказывать нечего: последний ход остаётся целиком"


async def _summary_task(uid, row):
    chat_id, model, sid = row["id"], row["model"], row["mcp_model_sid"]
    chat_core._busy(chat_id)
    if sid is None:
        return await _api_summary_task(uid, row)
    item, tool = await mcp_sections.check_chat_model(uid, sid, model)
    target = chat_records._mcp_chat_endpoint(item)
    limit = await mcp_sections.chat_model_window(uid, sid, model)
    return core.chat_summary_task(uid, row, None, limit, target, tool)


async def _api_summary_task(uid, row):
    conn = core.chat_summary_connection(uid, row)
    model = row["model"]
    limit = await chat_context.model_window(conn, model, sending=True)
    return core.chat_summary_task(uid, row, conn, limit, None, None)


async def summarize_dialog(uid: int, row, upto: str, *, keep_skill: bool = False, request=None) -> str:
    """Пересказ диалога `row` (строка `chats` учётки `uid`) до сообщения `upto` включительно — механизм «Сжать
    сейчас» (п. 30) без записи: из действующего пересказа (`chats.summary`, его граница не позже `upto`) и сообщений
    после него, без шапки прежнего пересказа и текста последнего навыка (`_for_summary`; `keep_skill` — с ним:
    «Новый диалог с итогом» пересказывает и его). Допуски — как у хода:
    идёт ответ — 409 `busy`; прямое подключение и предпросмотр Cleaner — 409 `no_compact`; нет
    подключения — 409 `no_connection`; модель снята или принудительный Cleaner — `_admit`; расшифровка без
    подтверждения — 409 `external`; окно модели неизвестно — 409 `no_limit`; сменилась модель — 409 `changed`;
    пересказывать нечего — 409 `nothing`. Запрос ведёт StreamTask вне STREAMS тем же `_round` (через Cleaner —
    `cleaner_route`); на это время диалог — в COMPACTING. Ошибки модели — 503 `card`, 502 `upstream`, 413 `context`."""
    st = await _summary_task(uid, row)
    if request is not None:
        auth.recheck(request)
    chat_id = st.chat_id
    handlers = chat_core, knowledge, chat_summary_plan._summary_plan, chat_context._too_big, mcp_client.row
    material = core.dialog_summary_material(state.DB, uid, st, upto, keep_skill, handlers)
    if material is None:
        raise HTTPException(409, {"code": "nothing", "message": NOTHING_TO_COMPACT})
    plan, seed, turns = material
    chat_limits.COMPACTING.add(chat_id)
    try:
        summary, words = await st._summarize(*plan, seed)
    finally:
        chat_limits.COMPACTING.discard(chat_id)
    return core.chat_summary_result(st, summary, words, keep_skill, seed, turns)


async def compact_chat(chat_id: str, request: Request):
    """«Сжать сейчас» (спека п. 30): всё до последнего сообщения пользователя — в хранимый пересказ (`chats.summary`)
    из прежнего пересказа и сообщений после него (`summarize_dialog`); последний ход остаётся дословно. Итог —
    граница пересказа и новая оценка заполнения (`_estimated`). В журнал — только id."""
    uid = request.state.user.id
    row = chat_core._chat_row(uid, chat_id)
    chat_core._busy(chat_id)
    before = core.dialog_summary_boundary(state.DB, row)
    if before is None:
        raise HTTPException(409, {"code": "nothing", "message": NOTHING_TO_COMPACT})
    summary = await summarize_dialog(uid, row, before, request=request)
    operations.check(uid)
    row = chat_core._chat_row(uid, chat_id)
    if not core.content_summary(state.DB, chat_id, before, summary, clock.NOW):
        raise HTTPException(409, {"code": "busy", "message": "диалог изменился во время сжатия — сожмите заново"})
    chat_limits.log.info("чат %s: пересказ сохранён до %s", chat_id[:8], before[:8])
    return {"summary_upto": before, **await _estimated(uid, row, chat_core.EstimateIn())}
