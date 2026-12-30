"""Окно модели, контекст хода, учёт токенов и завершение потоков."""
import asyncio
import chat_records
import cleaner_client as cleaner
import clock
import connections
import httpx
import knowledge
import profiles
import push
import state
import upstream
from studio_native import core, execute
from chat_core import (
    EditTurnIn, _max_images, _turn_history, compose, fill_photos,
)
from chat_limits import (
    ANSWERED, ANSWERED_MAX, ANSWERED_SEC, CONTEXT_KEEP, CONTEXT_RETRY_SEC, CONTEXT_TTL_SEC,
    DEFAULT_RATIO, EXCERPT_GUESS, INTERRUPTED, LIMITS, MODELS_TIMEOUT_SEC, NO_TOOLS, NO_TOOLS_SEC,
    RATIO_BLEND, RATIO_MIN_TOKENS, RATIO_RANGE, RESERVE_TOKENS, ROUNDS_KEY, ROUNDS_MAX, ROUNDS_MIN,
    STREAMS, TOOL_ROUNDS, USAGE_MARKS, log,
)
from typing import TYPE_CHECKING

from chat_summary_plan import _can_summarize
from connections import Connection
from dataclasses import dataclass
from fastapi import HTTPException

if TYPE_CHECKING:
    from chat_stream import StreamTask


async def model_window(conn: Connection, model: str, *, sending: bool = False) -> int | None:
    """Окно контекста модели (спека п. 31(б)): ручное значение профиля (`profiles.model_params`: модели, иначе
    подключения), иначе сообщённое шлюзом в списке моделей (`_listed`; оно же — в `model_facts.window`), иначе — если
    список прочитать не удалось — запомненное `model_facts.window`, затем размер из настроек модели; не узнать — None (тогда
    без проверки). У s06 окно алиаса меняется вместе с набором: ручное значение может его сузить."""
    return await execute(core.chat_model_window(conn, model, sending))


async def _listed(conn: Connection, model: str, *, retry_cache: bool = False, sending: bool = False) -> "tuple[bool, int | None]":
    """Окно модели из списка моделей подключения через сервер (`connections.context_size`, список запомнен в LIMITS
    на CONTEXT_TTL_SEC): (список прочитан, окно или None). Прямое подключение сервер не опрашивает — (False, None);
    при известном резервном окне повтор после неудачи — через CONTEXT_RETRY_SEC."""
    return await execute(core.chat_window_listing(conn, model, retry_cache, sending))


async def _list_windows(conn: Connection) -> "dict[str, int] | None":
    return await execute(core.chat_list_windows(conn))


def _too_big(tokens: int, limit: int) -> HTTPException:
    return HTTPException(413, {"code": "context", "message": (
        f"Не помещается в контекст модели: ~{round(tokens / 1000)} тыс. токенов при пределе {limit // 1000} тыс. "
        "Уберите документ или начните новый диалог.")})


def tool_rounds() -> int:
    """Кругов с инструментами на ответ: настройка администратора (`settings.chat_tool_rounds`), иначе TOOL_ROUNDS."""
    return core.dialog_round_limit(state.DB, ROUNDS_KEY, TOOL_ROUNDS, ROUNDS_MIN, ROUNDS_MAX)


def set_tool_rounds(value: int) -> None:
    core.dialog_set_round_limit(state.DB, ROUNDS_KEY, str(value))


@dataclass
class ToolCall:
    """Вызов инструмента из потока модели: `id` и имя — из первого куска, аргументы — склейкой кусков."""
    id: str
    name: str
    arguments: str


def _text_calls(text: str) -> "tuple[str, list[ToolCall]]":
    """Вызовы из блоков `<tool_call>{…}</tool_call>` текста круга: (текст без разобранных блоков, вызовы). Тело —
    объект JSON с `name` (строка 1–128 знаков); аргументы — словарь (в JSON), строка как есть, нет — `{}`, иное — в
    JSON. Тело не JSON, но имя в нём есть — вызов с телом вместо аргументов: инструмент откажет словами модели
    (неверные аргументы — шаг-ошибка, не ошибка хода). Имени нет — блок остаётся текстом."""
    rest, calls = core.text_calls(text)
    return rest, core.dialog_tool_batch(calls, ToolCall)


def _answered(st: "StreamTask", status: str) -> None:
    """Ответ готов или не получился (не «стоп» и не остановка службы): в «Готово за час» и уведомлением, как задание
    раздела, — сессиям, чья страница не на экране (`push.chat_answered`)."""
    core.answered_cache(ANSWERED, st.message_id, (st.user_id, st.chat_id, clock.NOW(), status),
                        ANSWERED_SEC, ANSWERED_MAX)
    push.chat_answered(st.user_id, st.chat_id, st.message_id, status == "done")


async def _cancel(streams: list["StreamTask"], *, shutdown=False) -> None:
    """Отменить и дождаться записи итога; задача, отменённая до старта, итог не пишет — его пишет здесь."""
    tasks = core.chat_cancel_tasks(streams, shutdown)
    await asyncio.gather(*tasks, return_exceptions=True)
    core.chat_cancel_finish(streams, STREAMS, INTERRUPTED, chat_records._finish, _ended_with, log)


def _stop_unstarted(chat_ids: set[str], message_id: str | None = None) -> None:
    """Ответы через сервер, чей поток ещё не запущен (ход читает фото), — сразу «остановлен»:
    дочитав фото, ход модель уже не зовёт (см. create_turn)."""
    core.dialog_stop_unstarted(state.DB, chat_ids, message_id, STREAMS, chat_records._finish)


async def stop_user(user_id: int) -> None:
    """Стирание истории, удаление или отключение учётки: идущие ответы пользователя останавливаются —
    модель не держит карту ради ответа, который уже некуда сохранить. Потоки — по user_id, а не по
    диалогам: поток диалога, который уже удалён, тоже его."""
    cleaner.forget(user_id)
    chats = core.dialog_active_ids(state.DB, user_id)
    _stop_unstarted(chats)
    await _cancel(core.dialog_streams(STREAMS, None, user_id, None, False))


async def stop_all() -> None:
    """Остановка службы: идущие ответы сохраняются с пометкой о перезапуске."""
    await _cancel(list(STREAMS.values()), shutdown=True)


def _ended_with(status: str, reasoning_sec: "float | None", metrics: "dict | None" = None) -> dict:
    """Данные события `done`: статус и секунды рассуждения, что записаны в `messages.reasoning_sec`, — страница
    пишет их, а не свои часы (иначе «1 с» до перечитывания и «2 с» после); `usage`, `gen_ms`, `total_ms` — всегда
    (`StreamTask.metrics`, иначе null)."""
    return core.chat_done(status, reasoning_sec, metrics)


def _known_links(chat_id: str) -> dict[str, str]:
    """Адреса, которые read_page и youtube_subtitles (по id ролика) могут читать в ходе (web.links: norm →
    адрес, спека 6.4): из сообщений
    пользователя и вложенных документов диалога и результаты поиска прежних ответов (`messages.tools`).
    Синхронно — в транзакции хода."""
    return core.dialog_known_links(state.DB, chat_id)


def _pending_scans(user_id: int, chat_id: str, atts: list, target=None, edit: EditTurnIn | None = None) -> list[str]:
    """Идущие сканы вложений хода и истории диалога (повтор сразу после «Остановить», пока документ
    отменяется): модели вложение уходит только готовым."""
    import ocr
    removed = edit.remove_attachment_ids if edit else ()
    return core.dialog_pending_scans(state.DB, user_id, chat_id, atts, target, removed, ocr.pending)


def _excerpt_limits(limit, ratio, extra):
    budget = None if limit is None else limit - RESERVE_TOKENS
    return budget, ratio, extra, knowledge.INLINE_TOKENS


def _excerpt_plan(uid: int, chat_id: str, upto: str, model: str, cap: int, system: str, limit: "int | None",
                  kbs: bool, vectors: bool = True, ratio: float = DEFAULT_RATIO,
                  extra: int = 0) -> tuple[set, list[dict]]:
    """Какие документы диалога модель хода получит выдержками, и сообщения для проверки контекста, где выдержки и блок
    баз диалога (`kbs`) — оценка EXCERPT_GUESS. Целиком — всё, что помещается в предел `limit` без RESERVE_TOKENS
    вместе с остальным запросом; не помещается — большие документы (длиннее knowledge.INLINE_TOKENS или самого
    предела) выдержками, с самого большого, пока не поместится; предел не известен — выдержками все, что длиннее
    knowledge.INLINE_TOKENS. Документы знаний вложений — по решению: выдержкам `knowledge.adopt`, целым —
    `knowledge.release` (отметка «модель видит выдержки» у вложения — `knowledge.big_attachments`); `vectors` False —
    документ без векторов (`knowledge.vectors_for`)."""
    history = _turn_history(chat_id, upto, model, cap)
    notes = EXCERPT_GUESS if kbs else "", EXCERPT_GUESS
    return history.plan(uid, system, _excerpt_limits(limit, ratio, extra), notes,
                        (knowledge.adopt, knowledge.release, vectors))


async def _turn_context(uid: int, chat_id: str, upto: str, model: str, conn: "Connection | None", system: str,
                        limit: "int | None", cut: set, cache: dict, refs: "dict | None" = None, *,
                        ratio: float = DEFAULT_RATIO, extra: int = 0, found: "list | None" = None, mcp_model=False) -> list[dict]:
    """Контекст хода после его записи: выдержки документов `cut` и блок баз диалога по сообщению `upto`
    (knowledge.for_turn, источник ждёт knowledge.TURN_TIMEOUT_SEC), проверка предела, фото (fill_photos; `refs` —
    StreamTask.photos для payload паузы), системное сообщение. Не помещается — HTTPException 413; файл фото не
    прочитался — OSError. `found` (список) получает найденные куски — источники шага «Знания» (`_knowledge_step`)."""
    return await execute(core.chat_turn_context((uid, chat_id, upto), (model, conn, system),
                                                (limit, ratio, extra, mcp_model), (cut, cache, refs, found)))


def _knowledge_step(found: list) -> "dict | None":
    """Шаг автоматического блока знаний под ответом (спека 2026-11-25 п. 28): источники найденного по вопросу хода;
    ничего не нашлось — None. `text` пуст — ради прежнего compose при откате; модели шаг не идёт (`auto`)."""
    return core.knowledge_step(knowledge.hits_view(found))


_with_block = core.knowledge_prefix


def spec_tokens(specs: list[dict], ratio: float = DEFAULT_RATIO) -> int:
    """Описания инструментов запроса в токенах — как `estimate_tokens`: знаки JSON / `ratio`."""
    return core.spec_tokens(specs, ratio)


def _usage_refused(response: httpx.Response) -> bool:
    """Отказ только о параметре метрик, без полей `input` и прочего эха запроса."""
    return core.dialog_usage_refused(response, upstream, USAGE_MARKS, profiles.REJECTED)


_usage_of = core.model_usage


request_chars = core.request_size


def note_usage(conn: Connection, model: str, chars: int, usage: dict) -> None:
    """Знаков на токен пары «подключение, модель» (`model_facts.ratio`) по `usage` ответа: запрос меньше
    RATIO_MIN_TOKENS и отношение вне RATIO_RANGE не учат; прежнее значение сдвигается на RATIO_BLEND к новому.
    Пишет только свой столбец: окно (`window`) — другого писателя."""
    params = RATIO_MIN_TOKENS, RATIO_RANGE, RATIO_BLEND
    core.dialog_model_usage(state.DB, conn, model, (chars, usage), params, connections.current_model_endpoint, clock.NOW)


async def _turn_specs(uid: int, row, conn: Connection, model: str, user_text: str = "", attachments=()) -> list[dict]:
    """Описания инструментов, которые ход через сервер диалога `row` отправил бы модели (для оценки заполнения):
    «Интернет» (`web.tools_for`, как `create_turn`), MCP набора — отбор и каталоги как у хода (`mcp_client.Tools.discover`
    с пределом подключения `profiles.max_tools`; холодный кэш — не дольше `mcp_sources.DEFAULT_WAIT_SEC`)
    и встроенные (`chat_tools.specs`; без них, пока шлюз их недавно не принял — NO_TOOLS)."""
    return await execute(core.chat_turn_specs(uid, row, conn, model, user_text, attachments))
