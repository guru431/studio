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
from studio_native import core, execute


async def _estimated(uid: int, row, body: "chat_core.EstimateIn") -> dict:
    """Тело маршрута `estimate`: {"tokens", "limit"} для диалога `row` (его же отдаёт `compact_chat`)."""
    return await execute(core.chat_estimate(uid, row, body))


NO_COMPACT = {"code": "no_compact", "message": "сжатие истории — для моделей через сервер Studio или MCP"}
NOTHING_TO_COMPACT = "пересказывать нечего: последний ход остаётся целиком"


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
    return await execute(core.chat_summarize_dialog(uid, row, upto, keep_skill, request))


async def compact_chat(chat_id: str, request: Request):
    """«Сжать сейчас» (спека п. 30): всё до последнего сообщения пользователя — в хранимый пересказ (`chats.summary`)
    из прежнего пересказа и сообщений после него (`summarize_dialog`); последний ход остаётся дословно. Итог —
    граница пересказа и новая оценка заполнения (`_estimated`). В журнал — только id."""
    return await execute(core.chat_compact_dialog(chat_id, request))
