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
import json
import logging

from fastapi import HTTPException

import access
import clock
import security
import state
from studio_native import core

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


def _key(session) -> tuple:
    if session.owner_id is None and session.uid is not None:
        user = access.studio_user(session.uid, session.sid)
    else:
        user = session.uid
    return session.sid, stamp(session.stamp), user


STAMP_ALIAS_PREFIX = "mcp_stamp_rotation:"


def cipher_stamp(secret_enc) -> str:
    return security.digest(secret_enc.decode("ascii") if isinstance(secret_enc, bytes) else secret_enc)


def stamp(secret_enc) -> str:
    """Отпечаток настроек MCP. Перешифровка базы сохраняет ссылки и согласия, изменения сервера их сбрасывают."""
    digest = cipher_stamp(secret_enc)
    row = state.DB.execute("SELECT value FROM settings WHERE key = ?", (STAMP_ALIAS_PREFIX + digest,)).fetchone()
    return row[0] if row is not None else digest


async def catalog(session, timeout, *, refresh=False) -> Catalog:
    """Каталог сервера из кэша или опросом в срок `timeout`. `refresh` — опросить заново, если запись старше
    REFRESH_MIN_SEC. Отказ (HTTPException) и истёкший срок (TimeoutError) списка инструментов уходят вызывающему
    и не кэшируются; подсказки — по возможности: их отказ или срок оставляют каталог без подсказок."""
    key = _key(session)
    found = CACHE.get(key)
    if found is not None:
        age = clock.NOW() - found.at
        if age < (REFRESH_MIN_SEC if refresh else CATALOG_TTL_SEC):
            return found
    async with asyncio.timeout(timeout) as limit:
        tools = await session.tools()
    prompts = []
    # Возможность объявляется объектом, часто пустым: `"prompts": {}`.
    if isinstance(session.capabilities.get("prompts"), dict):
        try:
            async with asyncio.timeout_at(limit.when()):
                prompts = await session.prompts()
        except (HTTPException, TimeoutError):
            log.info("mcp %d: подсказки не прочитаны", session.sid)
    item = Catalog(clock.NOW(), tools, session.instructions, prompts, session.capabilities, session.trimmed)
    CACHE.pop(key, None)
    CACHE[key] = item
    while len(CACHE) > CACHE_KEEP:
        del CACHE[next(iter(CACHE))]
    log.info("mcp %d: каталог, инструментов %d", session.sid, len(tools))
    return item


def forget(sid) -> None:
    for key in [key for key in CACHE if key[0] == sid]:
        del CACHE[key]


def _confirm(raw):
    """`true` или `{"message", "when"}` → `{"message": str | None, "when": [...]}`; иначе None. Пустой `when` —
    подтверждение всегда; неверное условие тоже делает подтверждение безусловным (ошибка разметки не снимает его)."""
    return core.mcp_confirmation(raw, CONFIRM_MESSAGE_MAX, CONFIRM_WHEN_MAX)


def hints(tool) -> dict:
    """Пометки инструмента: `open_world` (аннотация или известное имя), `confirm` (см. `_confirm`), `chat_files` —
    `max_bytes` из `_meta["studio/chat-files"]` или None, `poll` — опрос (`_meta["studio/poll"]`, только явное
    true): его повтор с теми же аргументами в одном ответе исполняется (`chat.StreamTask._calls`)."""
    return core.mcp_hints(tool, PUBLIC_WEB_TOOLS, CONFIRM_MESSAGE_MAX, CONFIRM_WHEN_MAX)


def chat_files(found: Catalog) -> "int | None":
    """Предел файлов чата сервера: `max_bytes` пометки `studio/chat-files` у его `artifact_upload`; нет — None
    (сервер файлов диалога не получает)."""
    upload = next((tool for tool in found.tools if isinstance(tool, dict) and tool.get("name") == "artifact_upload"),
                  None)
    return hints(upload)["chat_files"] if upload is not None else None


def confirm_needed(hint, args) -> bool:
    """Нужно ли подтверждение вызова с аргументами `args`: `hint` — результат `hints`. Без условий — всегда,
    с условиями — если выполнено хотя бы одно."""
    return core.confirm_needed(hint, args)


# ---- MCP в диалоге: действующий набор, выключенные и явно включённые инструменты, политика админа ----

def dialog_servers(uid, row, conn) -> list:
    """id действующих серверов диалога `row` (строка `chats`) по порядку: явно включённые (`mcp_ids`, только
    ещё доступные — `mcp_client.present`), затем общие включённые, открытые учётке и отмеченные «В диалоге по
    умолчанию» (`dialog_default`), кроме `mcp_off`, по id; не больше `mcp_client.MAX_SERVERS`. Личные и общие без
    отметки — только явно. Прямое подключение, Cleaner или диалог без подключения — общие по умолчанию молча не
    действуют (явные проверяет 409 хода и PATCH)."""
    import mcp_client

    explicit = mcp_client.present(uid, row["mcp_ids"])
    if row["mcp_model_sid"] is None and (conn is None or not conn.proxied or conn.cleaner):
        return explicit
    off = set(json.loads(row["mcp_off"]))
    defaults = [item["id"] for item in mcp_client.servers(uid, enabled_only=True)
                if item["user_id"] is None and item["dialog_default"] and item["id"] not in off
                and item["id"] not in explicit]
    return (explicit + defaults)[:mcp_client.MAX_SERVERS]


def tool_state(raw) -> tuple[dict, dict]:
    """`chats.mcp_tools_off` → (выключенные {sid: set(имён)}, явно включённые {sid: set(имён)}). Явно
    включённые лежат под ключом ON того же JSON: инструмент «с подтверждением» входит в набор хода только так."""
    data = json.loads(raw)
    on = data.pop(ON, {})
    return ({int(sid): set(names) for sid, names in data.items()},
            {int(sid): set(names) for sid, names in on.items()})


def policy(sid) -> dict:
    """Политика администратора для инструментов общего сервера: {имя: строка `mcp_tool_policy`}."""
    return {r["tool"]: r for r in state.DB.execute(
        "SELECT tool, open_world, confirm FROM mcp_tool_policy WHERE server_id = ?", (sid,))}


def effective(tool, rule=None) -> dict:
    """Пометки инструмента для Studio: подсказки сервера (`hints`), поверх — политика администратора `rule`
    (строка `mcp_tool_policy` общего сервера): `open_world` 0/1 — вместо подсказки; `confirm` 'never' —
    без подтверждения, JSON — по нему (неверный — подтверждение всегда), NULL — как у сервера."""
    hint = hints(tool)
    if rule is None:
        return hint
    if rule["open_world"] is not None:
        hint["open_world"] = bool(rule["open_world"])
    if rule["confirm"] == "never":
        hint["confirm"] = None
    elif rule["confirm"] is not None:
        try:
            hint["confirm"] = _confirm(json.loads(rule["confirm"])) or {"message": None, "when": []}
        except ValueError:
            hint["confirm"] = {"message": None, "when": []}
    return hint
