"""Каталоги MCP-серверов: инструменты, правила сервера (`instructions`), подсказки (`prompts`) и пометки
инструментов, которые Studio читает сама.

Кэш — по (сервер, отпечаток ключа, пользователь): общий сервер видит учётку по `access.studio_user` и может
отдавать разным учёткам разные списки; личный — по id учётки. Неудача не запоминается; правка, удаление и
«Проверить» сервера сбрасывают его записи (`forget`). Правила доступа (группы) в кэш не попадают — их применяет
потребитель. В журнал — только id и числа.

Пометки — свои ключи `_meta` (стандартного поля в MCP нет): `studio/confirm` — вызов с подтверждением,
`studio/chat-files` — инструмент принимает файлы чата, `studio/poll` — опрос, его повтор не пропускается.
Веб-инструмент — при явном `annotations.openWorldHint = true` или известном имени публичного веб-инструмента.
Для остальных неразмеченных инструментов «Интернет» не требуется. Настройка администратора имеет приоритет.
"""

import asyncio
from dataclasses import dataclass, field
import logging

import access
import clock
import state
from studio_native import core, execute

log = logging.getLogger("studio")

CATALOG_TTL_SEC = 300                        # срок записи кэша
CACHE_KEEP = 512                             # записей кэша; лишние — старейшие
INSTRUCTIONS_MAX = 4000                      # правила одного сервера в системном сообщении (режет chat_system)
INSTRUCTIONS_TOTAL = 12000                   # правила всех серверов хода
PUBLIC_WEB_TOOLS = frozenset({
    "web_search", "websearch", "search_web", "web_search_exa", "web_search_prime",
    "web_fetch", "webfetch", "web_reader", "webreader", "web_extract",
    "tavily_search", "tavily_extract", "tavily_crawl", "tavily_map",
    "brave_web_search", "firecrawl_search", "firecrawl_scrape", "firecrawl_crawl", "firecrawl_map",
})
LIST_SEC = 8                                 # срок опроса сервера для списка каталога
REFRESH_MIN_SEC = 10                         # «Обновить список» опрашивает сервер не чаще
DEFAULT_WAIT_SEC = 5                         # общий срок каталогов серверов по умолчанию на холодном кэше хода
ON = "on"                                    # ключ `chats.mcp_tools_off`: явно включённые инструменты {sid: [имена]}
CONFIRM_MESSAGE_MAX = 300
CONFIRM_WHEN_MAX = 16


@dataclass(frozen=True)
class Catalog:
    at: float
    tools: list
    instructions: str | None
    prompts: list
    capabilities: dict
    trimmed: bool = False                    # сервер предлагает больше `mcp_client.MAX_TOOLS` — список урезан
    chat_windows: dict[str, int | None] = field(default_factory=dict)


CACHE: dict[tuple, Catalog] = {}


_key = core.mcp_source_cache_key


STAMP_ALIAS_PREFIX = "mcp_stamp_rotation:"


# Перешифровка базы сохраняет отпечаток для ссылок и согласий.
cipher_stamp = core.mcp_cipher_stamp
stamp = core.mcp_server_stamp


async def catalog(session, timeout, *, refresh=False) -> Catalog:
    """Каталог сервера из кэша или опросом в срок `timeout`. `refresh` — опросить заново, если запись старше
    REFRESH_MIN_SEC. Отказ (HTTPException) и истёкший срок (TimeoutError) списка инструментов уходят вызывающему
    и не кэшируются; подсказки — по возможности: их отказ или срок оставляют каталог без подсказок."""
    return await execute(core.mcp_get_catalog(session, timeout, refresh))


async def _tools(session, timeout):
    async with asyncio.timeout(timeout) as limit:
        tools = await session.tools()
    return tools, limit.when()


async def _prompts(session, deadline):
    async with asyncio.timeout_at(deadline):
        return await session.prompts()


forget = core.mcp_forget_source
hints = core.mcp_source_hints
chat_files = core.mcp_catalog_upload_limit


# Нужно ли подтверждение вызова с аргументами `args`: `hint` — результат `hints`. Без условий — всегда,
# с условиями — если выполнено хотя бы одно.
confirm_needed = core.confirm_needed


# ---- MCP в диалоге: действующий набор, выключенные и явно включённые инструменты, политика админа ----

# Сначала явные доступные серверы, затем открытые общие по умолчанию.
dialog_servers = core.mcp_dialog_servers


tool_state = core.mcp_dialog_tool_state


# Правило администратора имеет приоритет над пометкой инструмента.
policy = core.mcp_current_policy
effective = core.mcp_effective_hints
