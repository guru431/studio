"""Встроенные инструменты чата, не из «Интернета» (`web.py`): их предлагает сервер в каждом ходе через сервер, кроме
Cleaner (`chat.StreamTask._read_model`). Спека 2026-11-21-studio-source-capabilities-design:

- `ask_user` (п. 17): вопрос пользователю кнопками; ход встаёт на паузу (`chat_pending.pause`), ответ продолжает
  тот же ответ;
- `todo_write` (п. 18): видимый план многошаговой работы — `messages.todo` ответа и событие SSE `todo`;
- `memory_save` / `memory_forget` (п. 18): личная память (`memory`), только при `users.memory_on`;
- `knowledge_search` (п. 15): поиск по базам знаний и большим вложениям диалога (`knowledge`);
- `sum_table`: точные суммы по видимому CSV/TSV с указанными моделью фильтрами и группами;
- `run_part` (спека 2026-11-25-studio-skills-status-local-models, п. 7): часть задачи отдельным запросом — исполняет
  `chat_parts.run` (сюда — только описание, счёт и отказы: `chat_parts` импортирует этот модуль).

Новый инструмент: спецификация, строка в `KIND_OF`, ветка в `chat_actions.rs`. В журнал — ничего: вопрос, ответ, план и
запрос пишет только шаг в `messages.tools` и `messages.todo`, текст памяти — только `user_memory` шифром."""

from fastapi import HTTPException

import chat_documents
import chat_native_tools
import chat_pending
import chat_projects
import chat_tables
import knowledge
import memory
import protected_policy
import prompt_catalog
import state
import web
from studio_native import core

QUESTION_MAX = 500
OPTIONS_MAX = 6
OPTION_MAX = 80
BAD_ARGS = "неверные аргументы ask_user — нужен вопрос до 500 знаков и не больше 6 вариантов до 80 знаков"

TODO_MAX = 20
TODO_TEXT_MAX = 200
TODO_STATUSES = ("pending", "in_progress", "done")
TODO_BAD = (f"неверные аргументы todo_write — нужен список items до {TODO_MAX} пунктов: text до {TODO_TEXT_MAX} знаков "
            "и status pending, in_progress или done")
TODO_SAVED = "План сохранён: пунктов — {0}. Пользователь видит его над ответом."

MEMORY_OFF = "память выключена пользователем"
MEMORY_GONE = "Подходящая запись в памяти не найдена. Ничего не удалено."
MEMORY_SAVED = "Запомнено."
MEMORY_FORGOTTEN = "Запись удалена из памяти."
#: память идёт в системное сообщение всех диалогов (и с «Интернетом», и прямых облачных): после защищённого
#: источника (`task.protected`, chats.protected_used) `memory_save` не пишет
MEMORY_PROTECTED = "после защищённого источника память не пишется"

KNOWLEDGE_ARGS = "неверные аргументы knowledge_search — нужен запрос до 500 знаков и список id баз"

#: часть большой задачи отдельным запросом с чистым контекстом (спека 2026-11-25-studio-skills-status-local-models,
#: п. 7, решение 15; исполняет `chat_parts.run`): предлагается, пока у последнего навыка диалога есть «по частям»
PARTS_MAX = 10                   # частей на ответ
PART_RESULT_MAX = 4000           # знаков итога части — модели и в шаг
PART_ROUNDS = 8                  # кругов инструментов внутри части, затем запрос без них
PART_TITLE_MAX = 200
PART_TASK_MAX = 20_000
#: внутри части не предлагаются и отказываются словами NOT_IN_PART: вложенные части, план, вопрос, запись в память
PART_EXCLUDED = {"run_part", "todo_write", "ask_user", "memory_save", "create_document", "sum_table"}
NOT_IN_PART = "этот инструмент недоступен внутри части"
#: шаг части без итога и ошибки (ответ прервался, пока часть шла) — модели в следующих ходах
PART_CUT = "часть не закончилась — итога нет"

(ASK_USER, TODO_WRITE, MEMORY_SAVE, MEMORY_FORGET, KNOWLEDGE_SEARCH, RUN_PART), KIND_OF = core.chat_builtin_schemas(
    (QUESTION_MAX, OPTIONS_MAX, OPTION_MAX), (TODO_MAX, TODO_TEXT_MAX, TODO_STATUSES),
    memory.ITEM_MAX, knowledge.QUERY_MAX, (PART_TITLE_MAX, PART_TASK_MAX), chat_native_tools.NAMES)
NAMES: set[str] = set(KIND_OF)
KINDS: set[str] = set(KIND_OF.values())          # виды их шагов в `messages.tools`


def for_model(step: dict) -> str:
    """Результат шага встроенного инструмента для модели; ошибка — без приписки «Интернета» (web.NOTHING). Шаг части
    без итога (прерван, пока шёл) — PART_CUT."""
    return core.builtin_text(step, PART_CUT)


def specs(task) -> list[dict]:
    """Встроенные инструменты хода `task` (`chat.StreamTask`): вопрос и план — всегда, при включённой памяти
    доступно сохранение, а при наличии записей — и удаление. Поиск по знаниям — когда есть базы или большие
    вложения (`knowledge.offered`), `run_part` — последним, пока последний навык диалога «по частям» (`parts_offered`)."""
    modules = chat_native_tools, chat_tables, chat_documents
    handlers = chat_projects.scope, knowledge.offered, _knowledge_spec, parts_offered
    return core.dialog_tool_specs(task, (ASK_USER, TODO_WRITE), modules, memory, handlers,
                                  (MEMORY_SAVE, MEMORY_FORGET, RUN_PART))


def parts_offered(chat_id: str) -> bool:
    """`run_part` предлагается (решение 14): последнее по порядку выбранное сообщение диалога с навыком
    (`messages.skill`) несёт отметку «по частям»."""
    row = core.dialog_recent_skill(state.DB, chat_id)
    return row is not None and core.skill_parts(row[0])


def part_refusal(call, words: str) -> dict:
    """Шаг отказа `run_part` до запуска (без номера и длительности): название — из аргументов, если оно строка."""
    return core.part_rejected(_args(call.arguments), words, PART_TITLE_MAX)


def _args(arguments: str) -> "dict | None":
    return web.args_of(arguments) if arguments.strip() else {}


def todo_items(arguments: str) -> "list[dict] | None":
    """План из аргументов `todo_write` (`[{text, status}]`, текст без пробелов по краям) или None — неверные."""
    return core.todo_items(_args(arguments), TODO_MAX, TODO_TEXT_MAX, TODO_STATUSES)


def _todo(task, call) -> dict:
    """План ответа: в `messages.todo` идущего ответа и событием SSE `todo {items}` (блок плана над ответом)."""
    return core.dialog_todo_action(state.DB, task, todo_items(call.arguments), TODO_BAD, TODO_SAVED)


async def _memory(task, call) -> dict:
    """`memory_save` / `memory_forget`: только при `users.memory_on`; `memory_save` после защищённого источника —
    MEMORY_PROTECTED. Шаг текста записи не хранит (память — шифром),
    `memory_forget` принимает номер из блока — первые знаки id своей записи."""
    checks = chat_projects.scope, protected_policy.dialog, _args, HTTPException
    labels = MEMORY_OFF, MEMORY_PROTECTED, MEMORY_SAVED, MEMORY_GONE, MEMORY_FORGOTTEN
    step, view = core.dialog_memory_action(task, call, memory, checks, labels)
    if view is not None:
        await chat_pending.pause(task, "confirm", call, view)
    return step


def _knowledge_spec(task) -> dict:
    bases = knowledge.bases(task.user_id)
    return core.knowledge_spec(KNOWLEDGE_SEARCH, bases, prompt_catalog.render("kb_scenarios") if bases else None)


async def _knowledge(task, call) -> dict:
    args = _args(call.arguments) or {}
    parsed = core.knowledge_arguments(args, knowledge.QUERY_MAX)
    if parsed is None:
        return {"kind": "knowledge", "error": KNOWLEDGE_ARGS}
    query, ids, filtered = parsed
    scope, internal = core.knowledge_search_scope(task, ids, knowledge, protected_policy.dialog)
    if filtered:
        import knowledge_records
        try:
            return await knowledge_records.filtered(task, args, scope, internal)
        except (ValueError, TypeError, HTTPException):
            return {"kind": "knowledge", "error": KNOWLEDGE_ARGS}
    hits = await knowledge.search(task.user_id, query, **scope, cache=task.knowledge_cache, internal=internal)
    return core.knowledge_tool_result(query, hits, knowledge.hits_view(hits), knowledge.NOTHING)


def _ask_view(arguments: str) -> "dict | None":
    """Вид карточки вопроса из аргументов модели или None — аргументы неверные."""
    return core.question_card(_args(arguments), QUESTION_MAX, OPTIONS_MAX, OPTION_MAX)


async def call(task, call) -> dict:
    """Вызов встроенного инструмента: шаг ответа. `ask_user` с верными аргументами ставит ход на паузу
    (`task.paused`): шаг даст ответ пользователя (`answer_step`). Внутри части (`task.part`) имена PART_EXCLUDED —
    отказ NOT_IN_PART; `run_part`, дошедший сюда, модели не предлагали — web.NOT_OFFERED."""
    operation, step = core.chat_builtin(task, call)
    if operation is None:
        return step
    result = await operation
    return step if step is not None else result
