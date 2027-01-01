"""Окно модели, контекст хода, учёт токенов и завершение потоков."""
import chat_records
import cleaner_client as cleaner
import clock
import connections
import knowledge
import profiles
import push
import state
import upstream
from studio_native import core, execute
from chat_core import _max_images, compose, fill_photos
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


_too_big = core.chat_context_error


# Кругов с инструментами на ответ: настройка администратора (`settings.chat_tool_rounds`), иначе TOOL_ROUNDS.
tool_rounds = core.chat_builtin_round_limit
set_tool_rounds = core.chat_set_rounds


@dataclass
class ToolCall:
    """Вызов инструмента из потока модели: `id` и имя — из первого куска, аргументы — склейкой кусков."""
    id: str
    name: str
    arguments: str


# Вызовы из блоков `<tool_call>{…}</tool_call>` текста круга: (текст без разобранных блоков, вызовы). Тело —
# объект JSON с `name` (строка 1–128 знаков); аргументы — словарь (в JSON), строка как есть, нет — `{}`, иное — в
# JSON. Тело не JSON, но имя в нём есть — вызов с телом вместо аргументов: инструмент откажет словами модели
# (неверные аргументы — шаг-ошибка, не ошибка хода). Имени нет — блок остаётся текстом.
_text_calls = core.chat_text_calls


# Ответ готов или не получился (не «стоп» и не остановка службы): в «Готово за час» и уведомлением, как задание
# раздела, — сессиям, чья страница не на экране (`push.chat_answered`).
_answered = core.chat_answered


async def _cancel(streams: list["StreamTask"], *, shutdown=False) -> None:
    """Отменить и дождаться записи итога; задача, отменённая до старта, итог не пишет — его пишет здесь."""
    await execute(core.chat_cancel_streams(streams, shutdown))


# Ответы через сервер, чей поток ещё не запущен (ход читает фото), — сразу «остановлен»:
# дочитав фото, ход модель уже не зовёт (см. create_turn).
_stop_unstarted = core.chat_stop_unstarted


async def stop_user(user_id: int) -> None:
    """Стирание истории, удаление или отключение учётки: идущие ответы пользователя останавливаются —
    модель не держит карту ради ответа, который уже некуда сохранить. Потоки — по user_id, а не по
    диалогам: поток диалога, который уже удалён, тоже его."""
    await execute(core.chat_stop_user(user_id))


async def stop_all() -> None:
    """Остановка службы: идущие ответы сохраняются с пометкой о перезапуске."""
    await execute(core.chat_stop_all())


# Данные события `done`: статус и секунды рассуждения, что записаны в `messages.reasoning_sec`, — страница
# пишет их, а не свои часы (иначе «1 с» до перечитывания и «2 с» после); `usage`, `gen_ms`, `total_ms` — всегда
# (`StreamTask.metrics`, иначе null).
_ended_with = core.chat_ended_with


# Адреса, которые read_page и youtube_subtitles (по id ролика) могут читать в ходе (web.links: norm →
# адрес, спека 6.4): из сообщений
# пользователя и вложенных документов диалога и результаты поиска прежних ответов (`messages.tools`).
# Синхронно — в транзакции хода.
_known_links = core.chat_known_links


# Идущие сканы вложений хода и истории диалога (повтор сразу после «Остановить», пока документ
# отменяется): модели вложение уходит только готовым.
_pending_scans = core.chat_scan_list


_excerpt_limits = core.chat_excerpt_limits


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
    return core.chat_choose_excerpts(uid, (chat_id, upto, model, cap), system, (limit, ratio, extra), kbs, vectors)


async def _turn_context(uid: int, chat_id: str, upto: str, model: str, conn: "Connection | None", system: str,
                        limit: "int | None", cut: set, cache: dict, refs: "dict | None" = None, *,
                        ratio: float = DEFAULT_RATIO, extra: int = 0, found: "list | None" = None, mcp_model=False) -> list[dict]:
    """Контекст хода после его записи: выдержки документов `cut` и блок баз диалога по сообщению `upto`
    (knowledge.for_turn, источник ждёт knowledge.TURN_TIMEOUT_SEC), проверка предела, фото (fill_photos; `refs` —
    StreamTask.photos для payload паузы), системное сообщение. Не помещается — HTTPException 413; файл фото не
    прочитался — OSError. `found` (список) получает найденные куски — источники шага «Знания» (`_knowledge_step`)."""
    return await execute(core.chat_turn_context((uid, chat_id, upto), (model, conn, system),
                                                (limit, ratio, extra, mcp_model), (cut, cache, refs, found)))


# Шаг автоматического блока знаний под ответом (спека 2026-11-25 п. 28): источники найденного по вопросу хода;
# ничего не нашлось — None. `text` пуст — ради прежнего compose при откате; модели шаг не идёт (`auto`).
_knowledge_step = core.chat_knowledge_step
_with_block = core.knowledge_prefix


def spec_tokens(specs: list[dict], ratio: float = DEFAULT_RATIO) -> int:
    """Описания инструментов запроса в токенах — как `estimate_tokens`: знаки JSON / `ratio`."""
    return core.spec_tokens(specs, ratio)


# Отказ только о параметре метрик, без полей `input` и прочего эха запроса.
_usage_refused = core.chat_usage_refused
_usage_of = core.model_usage
request_chars = core.request_size


# Знаков на токен пары «подключение, модель» (`model_facts.ratio`) по `usage` ответа: запрос меньше
# RATIO_MIN_TOKENS и отношение вне RATIO_RANGE не учат; прежнее значение сдвигается на RATIO_BLEND к новому.
# Пишет только свой столбец: окно (`window`) — другого писателя.
note_usage = core.chat_note_usage


async def _turn_specs(uid: int, row, conn: Connection, model: str, user_text: str = "", attachments=()) -> list[dict]:
    """Описания инструментов, которые ход через сервер диалога `row` отправил бы модели (для оценки заполнения):
    «Интернет» (`web.tools_for`, как `create_turn`), MCP набора — отбор и каталоги как у хода (`mcp_client.Tools.discover`
    с пределом подключения `profiles.max_tools`; холодный кэш — не дольше `mcp_sources.DEFAULT_WAIT_SEC`)
    и встроенные (`chat_tools.specs`; без них, пока шлюз их недавно не принял — NO_TOOLS)."""
    return await execute(core.chat_turn_specs(uid, row, conn, model, user_text, attachments))
