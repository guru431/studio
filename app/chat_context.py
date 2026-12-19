"""Окно модели, контекст хода, учёт токенов и завершение потоков."""
import asyncio
import chat_records
import chat_system
import chat_tables
import cleaner_client as cleaner
import cleaner_route
import clock
import connections
import httpx
import json
import knowledge
import math
import mcp_client
import mcp_sources
import model_options
import operations
import profiles
import protected_policy
import push
import state
import upstream
import web
from chat_core import (
    EditTurnIn, _attachments, _max_images, _messages, _prefix, _refused_turns, compose,
    estimate_tokens, fill_photos,
)
from chat_limits import (
    ANSWERED, ANSWERED_MAX, ANSWERED_SEC, CONTEXT_KEEP, CONTEXT_RETRY_SEC, CONTEXT_TTL_SEC,
    DEFAULT_RATIO, EXCERPT_GUESS, INTERRUPTED, LIMITS, MODELS_TIMEOUT_SEC, NO_TOOLS, NO_TOOLS_SEC,
    RATIO_BLEND, RATIO_MIN_TOKENS, RATIO_RANGE, RESERVE_TOKENS, ROUNDS_KEY, ROUNDS_MAX, ROUNDS_MIN,
    STREAMS, TOOL_CALL_NAME_RE, TOOL_CALL_RE, TOOL_ROUNDS, USAGE_MARKS, USAGE_REFUSAL, log,
)
from typing import TYPE_CHECKING

from chat_summary_plan import _can_summarize
from connections import Connection
from dataclasses import dataclass
from fastapi import HTTPException
from types import SimpleNamespace

if TYPE_CHECKING:
    from chat_stream import StreamTask


async def model_window(conn: Connection, model: str, *, sending: bool = False) -> int | None:
    """Окно контекста модели (спека п. 31(б)): ручное значение профиля (`profiles.model_params`: модели, иначе
    подключения), иначе сообщённое шлюзом в списке моделей (`_listed`; оно же — в `model_facts.window`), иначе — если
    список прочитать не удалось — запомненное `model_facts.window`, затем размер из настроек модели; не узнать — None (тогда
    без проверки). У s06 окно алиаса меняется вместе с набором: ручное значение может его сузить."""
    manual = profiles.model_params(conn, model).get("context_window")
    if manual is not None and not conn.s06:
        return manual
    fallback = model_options.get(conn, "chat", model).get("context_window")
    read, listed = await _listed(conn, model_options.api_id(conn, "chat", model), retry_cache=fallback is not None,
                                 sending=sending)
    if not connections.current_model_endpoint(conn):
        return manual if manual is not None else fallback
    if listed is not None:
        known = state.DB.execute("SELECT window FROM model_facts WHERE connection_id = ? AND model = ?",
                                 (conn.id, model)).fetchone()
        if known is None or known[0] != listed:      # окно — только своим столбцом: отношение — другого писателя
            state.DB.execute("INSERT INTO model_facts(connection_id, model, window, updated) VALUES (?, ?, ?, ?)"
                             " ON CONFLICT(connection_id, model) DO UPDATE SET window = excluded.window,"
                             " updated = excluded.updated", (conn.id, model, listed, clock.NOW()))
        return min(manual, listed) if manual is not None else listed
    if conn.s06:
        # A remembered window can belong to a larger deployment behind the same alias.
        return manual if manual is not None else fallback
    if not read:
        known = state.DB.execute("SELECT window FROM model_facts WHERE connection_id = ? AND model = ?",
                                 (conn.id, model)).fetchone()
        if known is not None and known[0] is not None:
            return known[0]
    return fallback


async def _listed(conn: Connection, model: str, *, retry_cache: bool = False, sending: bool = False) -> "tuple[bool, int | None]":
    """Окно модели из списка моделей подключения через сервер (`connections.context_size`, список запомнен в LIMITS
    на CONTEXT_TTL_SEC): (список прочитан, окно или None). Прямое подключение сервер не опрашивает — (False, None);
    при известном резервном окне повтор после неудачи — через CONTEXT_RETRY_SEC."""
    if not conn.proxied:
        return False, None
    now = clock.NOW()
    for key in [k for k, (at, lengths) in LIMITS.items()
                if not 0 <= now - at < (CONTEXT_RETRY_SEC if lengths is None else CONTEXT_TTL_SEC)]:
        del LIMITS[key]
    key = (conn.user_id, *connections.model_endpoint(conn))
    if key in LIMITS:
        at, lengths = LIMITS[key]
        # Revalidate a rotating deployment before inference; debounce the typing indicator.
        if not conn.s06 or (not sending and now - at < 5):
            return (False, None) if lengths is None else (True, lengths.get(model))
    lengths = await _list_windows(conn)
    if lengths is not None or retry_cache:
        while len(LIMITS) >= CONTEXT_KEEP:
            del LIMITS[next(iter(LIMITS))]
        LIMITS[key] = (clock.NOW(), lengths)
    return (False, None) if lengths is None else (True, lengths.get(model))


async def _list_windows(conn: Connection) -> "dict[str, int] | None":
    if conn.routed:                                  # список — только через Cleaner (`cleaner_route.models`)
        try:
            items = await cleaner_route.models(conn)
        except HTTPException:
            return None
        return {m["id"]: m["context_length"] for m in reversed(items) if "context_length" in m}
    try:
        r = await upstream.request(conn, "GET", connections.models_url(conn), timeout=MODELS_TIMEOUT_SEC)
    except (httpx.HTTPError, upstream.UpstreamRefused):
        return None
    data = upstream.json_body(r).get("data") if r.is_success else None
    if not isinstance(data, list):
        return None
    items = await connections.catalogue_items(conn, data)
    return {m["id"]: m["context_length"] for m in reversed(items) if "context_length" in m}


def _too_big(tokens: int, limit: int) -> HTTPException:
    return HTTPException(413, {"code": "context", "message": (
        f"Не помещается в контекст модели: ~{round(tokens / 1000)} тыс. токенов при пределе {limit // 1000} тыс. "
        "Уберите документ или начните новый диалог.")})


def tool_rounds() -> int:
    """Кругов с инструментами на ответ: настройка администратора (`settings.chat_tool_rounds`), иначе TOOL_ROUNDS."""
    row = state.DB.execute("SELECT value FROM settings WHERE key = ?", (ROUNDS_KEY,)).fetchone()
    try:
        value = int(row[0]) if row is not None else TOOL_ROUNDS
    except (TypeError, ValueError):
        return TOOL_ROUNDS
    return min(max(value, ROUNDS_MIN), ROUNDS_MAX)


def set_tool_rounds(value: int) -> None:
    state.DB.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (ROUNDS_KEY, str(value)))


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
    calls = []

    def take(found: "re.Match") -> str:
        body = found.group(1).strip()
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            named = TOOL_CALL_NAME_RE.search(body)
            if named is None:
                return found.group(0)
            calls.append(ToolCall("", named.group(1), body))
            return ""
        name = data.get("name") if isinstance(data, dict) else None
        if not isinstance(name, str) or not 1 <= len(name) <= 128:
            return found.group(0)
        args = data.get("arguments", "{}")
        if not isinstance(args, str):                 # словарь и прочее — в JSON
            try:
                args = json.dumps(args, ensure_ascii=False)
            except RecursionError:
                args = body
        calls.append(ToolCall("", name, args))
        return ""

    rest = TOOL_CALL_RE.sub(take, text)
    return rest.strip(), calls


def _answered(st: "StreamTask", status: str) -> None:
    """Ответ готов или не получился (не «стоп» и не остановка службы): в «Готово за час» и уведомлением, как задание
    раздела, — сессиям, чья страница не на экране (`push.chat_answered`)."""
    now = clock.NOW()
    for key in [key for key, item in ANSWERED.items() if now - item[2] >= ANSWERED_SEC]:
        del ANSWERED[key]
    ANSWERED[st.message_id] = (st.user_id, st.chat_id, now, status)
    if len(ANSWERED) > ANSWERED_MAX:
        del ANSWERED[next(iter(ANSWERED))]
    push.chat_answered(st.user_id, st.chat_id, st.message_id, status == "done")


async def _cancel(streams: list["StreamTask"]) -> None:
    """Отменить и дождаться записи итога; задача, отменённая до старта, итог не пишет — его пишет здесь."""
    for st in streams:
        st.task.cancel()
    await asyncio.gather(*(st.task for st in streams), return_exceptions=True)
    for st in streams:
        status = "error" if st.shutdown else "stopped"
        thought, metrics = st.thought_out(), st.metrics()
        try:                                         # сбой одного итога не оставляет прочие (и lifespan) без своих
            if chat_records._finish(st.message_id, st.chat_id, st.content + (INTERRUPTED if st.shutdown else ""), status, *thought,
                       **metrics):
                st.put("done", _ended_with(status, thought[1], metrics))
        except Exception as e:                       # noqa: BLE001
            log.warning("чат %s: ответ %s — итог не записан (%s)", st.chat_id[:8], st.message_id[:8], type(e).__name__)
        finally:
            if STREAMS.get(st.message_id) is st:
                del STREAMS[st.message_id]


def _stop_unstarted(chat_ids: set[str], message_id: str | None = None) -> None:
    """Ответы через сервер, чей поток ещё не запущен (ход читает фото), — сразу «остановлен»:
    дочитав фото, ход модель уже не зовёт (см. create_turn)."""
    for chat_id in chat_ids:
        for row in state.DB.execute("SELECT id FROM messages WHERE chat_id = ? AND via = 'server'"
                                    " AND status = 'streaming'", (chat_id,)).fetchall():
            if row["id"] not in STREAMS and (message_id is None or row["id"] == message_id):
                chat_records._finish(row["id"], chat_id, "", "stopped")


async def stop_user(user_id: int) -> None:
    """Стирание истории, удаление или отключение учётки: идущие ответы пользователя останавливаются —
    модель не держит карту ради ответа, который уже некуда сохранить. Потоки — по user_id, а не по
    диалогам: поток диалога, который уже удалён, тоже его."""
    cleaner.forget(user_id)
    chats = {r["id"] for r in state.DB.execute("SELECT id FROM chats WHERE user_id = ? AND deleted IS NULL",
                                               (user_id,))}
    _stop_unstarted(chats)
    await _cancel([st for st in STREAMS.values() if st.user_id == user_id])


async def stop_all() -> None:
    """Остановка службы: идущие ответы сохраняются с пометкой о перезапуске."""
    streams = list(STREAMS.values())
    for st in streams:
        st.shutdown = True
    await _cancel(streams)


def _ended_with(status: str, reasoning_sec: "float | None", metrics: "dict | None" = None) -> dict:
    """Данные события `done`: статус и секунды рассуждения, что записаны в `messages.reasoning_sec`, — страница
    пишет их, а не свои часы (иначе «1 с» до перечитывания и «2 с» после); `usage`, `gen_ms`, `total_ms` — всегда
    (`StreamTask.metrics`, иначе null)."""
    return ({"status": status} | ({"reasoning_sec": reasoning_sec} if reasoning_sec is not None else {})
            | {"usage": None, "gen_ms": None, "total_ms": None} | (metrics or {}))


def _known_links(chat_id: str) -> dict[str, str]:
    """Адреса, которые read_page и youtube_subtitles (по id ролика) могут читать в ходе (web.links: norm →
    адрес, спека 6.4): из сообщений
    пользователя и вложенных документов диалога и результаты поиска прежних ответов (`messages.tools`).
    Синхронно — в транзакции хода."""
    known = {}
    for row in state.DB.execute("SELECT role, content, tools FROM messages WHERE chat_id = ? AND unchosen = 0",
                                (chat_id,)):
        if row["role"] == "user":
            known |= web.links(row["content"])
        for step in json.loads(row["tools"] or "[]"):
            known |= web.found_links(step)
    for row in state.DB.execute("SELECT a.text FROM attachments a JOIN messages m ON m.id = a.message_id"
                                " WHERE m.chat_id = ? AND a.kind = 'document'", (chat_id,)):
        known |= web.links(row["text"])
    return known


def _pending_scans(user_id: int, chat_id: str, atts: list, target=None, edit: EditTurnIn | None = None) -> list[str]:
    """Идущие сканы вложений хода и истории диалога (повтор сразу после «Остановить», пока документ
    отменяется): модели вложение уходит только готовым."""
    import ocr
    earlier = " AND (m.created, m.rowid) <= (?, ?)" if target is not None else ""
    args = (chat_id, target["created"], target["rowid"]) if target is not None else (chat_id,)
    removed = edit.remove_attachment_ids if edit else ()
    ids = [a["id"] for a in atts if a["kind"] == "document"] + [r["id"] for r in state.DB.execute(
        "SELECT a.id FROM attachments a JOIN messages m ON m.id = a.message_id WHERE m.chat_id = ?"
        " AND a.kind = 'document'" + earlier, args) if r["id"] not in removed]
    return ocr.pending(user_id, ids)


def _sent_documents(chat_id: str, upto: str, model: str) -> list:
    """Документы с текстом, которые `compose` до `upto` отдаёт модели (без вложений отказанных ходов)."""
    rows, atts, out = _messages(chat_id), _attachments(chat_id), []
    refused = _refused_turns(rows, model) - {upto}
    for row in rows:
        if row["role"] == "user" and row["status"] in ("done", "stopped") and row["id"] not in refused:
            out += [a for a in atts.get(row["id"], []) if a["kind"] == "document" and a["text"]]
        if row["id"] == upto:
            break
    return out


def _plan_excerpts(docs: list, system: str, limit: "int | None", guess, ratio: float = DEFAULT_RATIO,
                   extra: int = 0) -> tuple[set, list[dict]]:
    """Выбрать документы, которые нужно представить выдержками, без изменения индекса; `extra` — токены описаний
    инструментов хода."""
    sizes = {a["id"]: estimate_tokens([{"role": "user", "content": a["text"]}], ratio) for a in docs}
    edge = knowledge.INLINE_TOKENS if limit is None else min(knowledge.INLINE_TOKENS, limit - RESERVE_TOKENS)
    big = sorted((i for i, n in sizes.items() if n > edge), key=lambda i: sizes[i], reverse=True)
    cut = set(big) if limit is None else set()
    messages = guess(cut)
    for att_id in big if limit is not None else ():
        if estimate_tokens(chat_system.wrap(system, messages), ratio) + extra <= limit - RESERVE_TOKENS:
            break
        cut.add(att_id)
        messages = guess(cut)
    return cut, messages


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
    docs = _sent_documents(chat_id, upto, model)
    own = {a["id"] for a in _attachments(chat_id).get(upto, [])}
    def guess(cut):
        # найденное по вопросу в документах истории (knowledge.for_turn) — ещё один блок в сообщении хода
        history = EXCERPT_GUESS if cut - own else ""
        return _with_block(compose(chat_id, upto, model, cap, dict.fromkeys(cut, EXCERPT_GUESS)),
                           (EXCERPT_GUESS if kbs else "") + history)

    if limit is not None and limit <= RESERVE_TOKENS + extra:
        # Отказ до индексации, в том числе после асинхронного распознавания вложений.
        return set(), guess(set())
    cut, messages = _plan_excerpts(docs, system, limit, guess, ratio, extra)
    for a in docs:
        if a["id"] in cut:
            knowledge.adopt(uid, a["id"], a["name"], a["text"], vectors)
    knowledge.release([a["id"] for a in docs if a["id"] not in cut])
    return cut, messages


async def _turn_context(uid: int, chat_id: str, upto: str, model: str, conn: "Connection | None", system: str,
                        limit: "int | None", cut: set, cache: dict, refs: "dict | None" = None, *,
                        ratio: float = DEFAULT_RATIO, extra: int = 0, found: "list | None" = None, mcp_model=False) -> list[dict]:
    """Контекст хода после его записи: выдержки документов `cut` и блок баз диалога по сообщению `upto`
    (knowledge.for_turn, источник ждёт knowledge.TURN_TIMEOUT_SEC), проверка предела, фото (fill_photos; `refs` —
    StreamTask.photos для payload паузы), системное сообщение. Не помещается — HTTPException 413; файл фото не
    прочитался — OSError. `found` (список) получает найденные куски — источники шага «Знания» (`_knowledge_step`)."""
    asked = state.DB.execute("SELECT content FROM messages WHERE id = ?", (upto,)).fetchone()
    own = {a["id"] for a in _attachments(chat_id).get(upto, [])}
    internal = protected_policy.dialog(uid, chat_id) or bool(conn and conn.routed)
    excerpts, block = await knowledge.for_turn(uid, chat_id, asked["content"] if asked else "", cut, cache,
                                               own=own, found=found, internal=internal)
    composed = _with_block(compose(chat_id, upto, model, _max_images(conn, model), excerpts), block)
    tokens = estimate_tokens(chat_system.wrap(system, composed), ratio) + extra
    if (limit is not None and tokens > limit - RESERVE_TOKENS
            and not _can_summarize(conn, chat_system.wrap(system, composed), limit, ratio, extra, mcp_model=mcp_model)):
        log.info("чат %s: ход не помещается в контекст (~%d токенов)", chat_id[:8], tokens)
        raise _too_big(tokens, limit)
    photos = await fill_photos(chat_id, uid, composed, refs)
    operations.check(uid)
    return chat_system.wrap(system, photos)


def _knowledge_step(found: list) -> "dict | None":
    """Шаг автоматического блока знаний под ответом (спека 2026-11-25 п. 28): источники найденного по вопросу хода;
    ничего не нашлось — None. `text` пуст — ради прежнего compose при откате; модели шаг не идёт (`auto`)."""
    hits = knowledge.hits_view(found)
    if not hits:
        return None
    return {"kind": "knowledge", "auto": True, "found": len(hits),
            "sources": list(dict.fromkeys(h["doc"] for h in hits)), "hits": hits, "text": ""}


def _with_block(messages: list[dict], block: str) -> list[dict]:
    """Найденное в базах диалога — в начало сообщения пользователя хода (последнего в `messages`)."""
    if block and messages and messages[-1]["role"] == "user":
        messages[-1]["content"] = _prefix(block, messages[-1]["content"])
    return messages


def spec_tokens(specs: list[dict], ratio: float = DEFAULT_RATIO) -> int:
    """Описания инструментов запроса в токенах — как `estimate_tokens`: знаки JSON / `ratio`."""
    return math.ceil(len(json.dumps(specs, ensure_ascii=False)) / ratio) if specs else 0


def _usage_refused(response: httpx.Response) -> bool:
    """Отказ только о параметре метрик, без полей `input` и прочего эха запроса."""
    if response.status_code not in (400, 422):
        return False
    body = upstream.json_body(response)
    detail = body.get("detail")
    if isinstance(detail, list):
        return bool(detail) and all(
            isinstance(item, dict) and item.get("type") in ("extra_forbidden", "value_error.extra")
            and isinstance(item.get("loc"), list) and any(mark in item["loc"] for mark in USAGE_MARKS)
            for item in detail)
    words = upstream.message(response, body=body) if body else response.text[:300]
    return bool(words and USAGE_REFUSAL.search(words))


def _usage_of(raw: dict) -> dict:
    """`usage` шлюза → `{in, out, cached, reasoning}`: только целые >= 0 (не bool); чего нет — ключа нет."""
    def number(value):
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None

    given, made = raw.get("prompt_tokens_details"), raw.get("completion_tokens_details")
    found = {"in": number(raw.get("prompt_tokens")), "out": number(raw.get("completion_tokens")),
             "cached": number(given.get("cached_tokens")) if isinstance(given, dict) else None,
             "reasoning": number(made.get("reasoning_tokens")) if isinstance(made, dict) else None}
    return {key: value for key, value in found.items() if value is not None}


def request_chars(payload: dict) -> "int | None":
    """Знаков в запросе к модели: текст сообщений, аргументы `tool_calls` и описания инструментов (JSON); в запросе
    есть картинка — None (её токены по знакам не посчитать)."""
    chars = 0
    for message in payload.get("messages") or []:
        content = message.get("content")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict) or part.get("type") != "text":
                    return None
                chars += len(part.get("text") or "")
        for tc in message.get("tool_calls") or []:
            chars += len((tc.get("function") or {}).get("arguments") or "")
    if payload.get("tools"):
        chars += len(json.dumps(payload["tools"], ensure_ascii=False))
    return chars


def note_usage(conn: Connection, model: str, chars: int, usage: dict) -> None:
    """Знаков на токен пары «подключение, модель» (`model_facts.ratio`) по `usage` ответа: запрос меньше
    RATIO_MIN_TOKENS и отношение вне RATIO_RANGE не учат; прежнее значение сдвигается на RATIO_BLEND к новому.
    Пишет только свой столбец: окно (`window`) — другого писателя."""
    tokens = usage.get("in")
    if tokens is None or tokens < RATIO_MIN_TOKENS or chars <= 0:
        return
    ratio = chars / tokens
    if not RATIO_RANGE[0] <= ratio <= RATIO_RANGE[1]:
        return
    if not connections.current_model_endpoint(conn):
        return
    row = state.DB.execute("SELECT ratio FROM model_facts WHERE connection_id = ? AND model = ?",
                           (conn.id, model)).fetchone()
    if row is not None and row[0] is not None:
        ratio = row[0] + RATIO_BLEND * (ratio - row[0])
    state.DB.execute("INSERT INTO model_facts(connection_id, model, ratio, updated) VALUES (?, ?, ?, ?)"
                     " ON CONFLICT(connection_id, model) DO UPDATE SET ratio = excluded.ratio,"
                     " updated = excluded.updated", (conn.id, model, ratio, clock.NOW()))


async def _turn_specs(uid: int, row, conn: Connection, model: str, user_text: str = "", attachments=()) -> list[dict]:
    """Описания инструментов, которые ход через сервер диалога `row` отправил бы модели (для оценки заполнения):
    «Интернет» (`web.tools_for`, как `create_turn`), MCP набора — отбор и каталоги как у хода (`mcp_client.Tools.discover`
    с пределом подключения `profiles.max_tools`; холодный кэш — не дольше `mcp_sources.DEFAULT_WAIT_SEC`)
    и встроенные (`chat_tools.specs`; без них, пока шлюз их недавно не принял — NO_TOOLS)."""
    import chat_tools
    kinds = web.tools_for(conn) if row["web"] and not row["protected_used"] else []
    tools = mcp_client.Tools(uid, row["id"], mcp_sources.dialog_servers(uid, row, conn), conn=conn, model=model)
    try:
        await tools.discover()
        specs = web.specs(tools.adopt_search(kinds)) + tools.specs
    finally:
        await tools.close()
    if clock.NOW() - NO_TOOLS.get((conn.id, model), -math.inf) >= NO_TOOLS_SEC:
        pending_table = not (conn.cleaner or conn.routed or row["protected_used"]) and any(
            a["name"].lower().endswith((".csv", ".tsv")) and a["kind"] == "document" and not a["cleaner_used"]
            and a["source_transcript_id"] is None and 0 < a["chars"] <= chat_tables.MAX_CHARS for a in attachments)
        specs += chat_tools.specs(SimpleNamespace(user_id=uid, chat_id=row["id"], user_text=user_text, conn=conn,
                                                  protected=bool(row["protected_used"]), estimating=True,
                                                  pending_table=pending_table))
    return specs
