"""Выполнение хода и события SSE."""
import chat_context
import chat_core
import chat_limits
import chat_records
import chat_summary_plan
from connections import Connection
from studio_native import core
from dataclasses import dataclass
from dataclasses import field
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from image_upload import normalize_image
import asyncio
import capabilities
import card
import chat_handoff
import chat_skills
import chat_system
import cleaner_client as cleaner
import cleaner_route
import clock
import connections
import httpx
import images
import knowledge
import lock_policy
import math
import mcp_client
import mcp_sections
import mcp_sources
import media
import model_options
import profiles
import protected_policy
import sections
import sqlite3
import state
import upstream
import uuid
import web


def _http_message(exc: HTTPException) -> str:
    detail = exc.detail
    return str(detail.get("message") or "Ошибка запроса") if isinstance(detail, dict) else str(detail)


@dataclass(eq=False)
class StreamTask:
    """Запрос к модели ответа `message_id`; очередь — события для потока SSE: ("ping", None),
    ("delta", текст), ("think", текст или None), ("tool", {kind, label}), ("source", метаданные источника),
    ("ocr", {page, pages}) — ход скана, которого
    ждёт ответ (`scans`), ("wait", {seconds} или None) — ожидание карты после 503 шлюза студии (None — шлюз
    принял запрос), ("done", статус) или ("error", слова). Поток SSE закрылся
    (клиент ушёл) — `listening` гаснет, и события больше не копятся: ответ только дочитывается и сохраняется.

    `tools` — виды инструментов «Интернета» (web.tools_for; пусто — запрос без tools, как прежде): модель
    зовёт их кругами (не больше tool_rounds, в круге — не больше CALLS_PER_ROUND), шаги — в `steps` и сразу в
    `messages.tools`. Перед каждым вызовом и кругом — срок ответа и `chats.web` заново: выключили — вызова нет,
    и дальше запросы без tools. `known` — адреса, которые read_page может читать, и ролики (по id) для
    youtube_subtitles (`_known_links` и найденное поиском этого ответа).

    Рассуждение модели (`delta.reasoning_content`, иначе `delta.reasoning`) — `_think`: видно (`thinking` не
    False) — текстом в `reasoning` и событием `think`, секунды — `reasoning_sec`; кнопка выключена — только
    «думает». Модели оно назад не уходит: ни в круге инструментов, ни в следующем ходе (compose)."""
    user_id: int
    chat_id: str
    message_id: str
    conn: Connection | None
    model: str
    messages: list
    mcp_model_sid: int | None = None
    mcp_model_target: tuple | None = None
    mcp_model_tool: dict | None = field(default=None, repr=False)
    answer: core.TurnText = field(default_factory=core.TurnText, repr=False)
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    listening: bool = True
    task: asyncio.Task | None = None
    fresh: bool = False          # данные с прошлого маркера пингов
    saved: float = 0.0
    deadline: float = math.inf   # срок всего ответа (STREAM_TOTAL_SEC), ставит _read
    shutdown: bool = False
    tools: list[str] = field(default_factory=list)
    mcp: object = field(default=None, repr=False)
    mcp_ids: list[int] = field(default_factory=list)        # действующий набор (mcp_sources.dialog_servers)
    mcp_explicit: list[int] = field(default_factory=list)   # его явно включённые
    mcp_rules: str = field(default="", repr=False)          # кусок 5 (chat_system.mcp_block) — во всех кругах
    limit: int | None = None     # предел контекста модели (chat.model_window); None — без обрезки результатов
    ratio: float = field(default_factory=lambda: chat_limits.DEFAULT_RATIO)     # знаков на токен пары (chat.ratio) — снимок на начало хода
    spec_size: int = 0               # токенов описаний инструментов идущего круга (spec_tokens)
    forced: bool = False             # шлюз уже отказал по длине: сжато принудительно, второй отказ — слова
    steps: list[dict] = field(default_factory=list)
    _encoded_steps: list[str] = field(default_factory=list, init=False, repr=False)
    known: dict[str, str] = field(default_factory=dict, repr=False)
    #: кнопка «Рассуждение» хода: None — модель без кнопки (параметра в запросе нет), иначе `enable_thinking`
    thinking: bool | None = None
    reasoning: core.TurnText = field(default_factory=core.TurnText, repr=False)
    reasoning_sec: float = 0.0   # его длительность по кончившимся отрезкам
    think_from: float | None = None   # начало идущего отрезка: от первого куска рассуждения до текста ответа
    reasoning_cut: bool = False  # модель без кнопки дошла до REASONING_MAX: дальше рассуждение не хранится
    stray: int = 0             # знаков рассуждения при выключенной кнопке
    thought: float = -math.inf   # когда ушло последнее `think {}`
    #: сканы, которых ждёт ход (ocr.py): `messages` пуст, контекст до `user_message_id` собирает _await_scans
    scans: list[str] = field(default_factory=list)
    user_message_id: str | None = None
    #: знания хода: документы, которые модель получит выдержками (`_excerpt_plan`), и нужен ли поиск — тогда `messages`
    #: пуст, контекст до `user_message_id` собирает `_context` уже в потоке (пинги идут); кэш — на весь ход
    #: (knowledge.for_turn и `knowledge_search`: вектор запроса, отказ источника)
    cut: set = field(default_factory=set, repr=False)
    search: bool = False
    knowledge_cache: dict = field(default_factory=dict, repr=False)
    page_cache: dict = field(default_factory=dict, repr=False)
    scan_state: dict | None = None   # ход распознавания для страницы ({page, pages}), пока ждём
    cleaner_preview: object = field(default=None, repr=False)
    #: подключение через Cleaner (`conn.routed`): id чата Cleaner диалога (`cleaner_route.context`); продолжение после
    #: паузы его не знает — первый круг спросит заново
    cleaner_chat: str | None = None
    #: ждём карту (503 шлюза): (начало ожидания — для слов, начало отсчёта срока WAIT_MAX_SEC); не ждём — None
    card_wait: "tuple[float, float] | None" = None
    gave_up: bool = False        # «Не ждать»: отмена ожидания — ошибка GAVE_UP, а не «остановлено»
    freed: bool = False          # модели картинок отпущены (первый 503 локальной модели, раз на ход)
    #: параметры профиля и диалога — снимок на начало хода, в каждый круг
    params: dict = field(default_factory=dict)
    sampling: dict = field(default_factory=dict)
    #: куски 1–3 системного сообщения (chat_system.base) — ходу со сканом: контекст соберёт _await_scans
    system: str = field(default="", repr=False)
    #: продолжение после паузы (chat_pending): payload паузы и ответ `{kind, action, answer}`; новый ход — None
    resume: "dict | None" = field(default=None, repr=False)
    paused: str | None = None    # id паузы, на которой ход кончился (chat_pending.pause)
    rounds: int = 0              # кругов с исполненными вызовами (предел — tool_rounds)
    #: ключи исполненных вызовов ответа (`_seen_key`): повтор с теми же аргументами — шаг duplicate без вызова
    seen: set = field(default_factory=set, repr=False)
    rest: list = field(default_factory=list, repr=False)   # вызовы круга после идущего — в payload паузы
    index: int = 0               # номер идущего вызова в круге (CALLS_PER_ROUND)
    #: вызов, которому «Запустить» дано этой паузой, — сам объект первого вызова продолжения (`is`, не id: id даёт
    #: шлюз или модель, и вызов следующего круга с тем же id подтверждения не получает)
    confirmed: "chat_context.ToolCall | None" = field(default=None, repr=False)
    confirmed_contract: str | None = field(default=None, repr=False)
    #: вызовы продолжения, чьих инструментов больше нет: [(объект вызова, (сервер, инструмент))] — тоже по `is`
    gone: list = field(default_factory=list, repr=False)
    #: картинки запроса: data: URL → id media (fill_photos) — payload паузы хранит их ссылкой (photo_refs)
    photos: dict = field(default_factory=dict, repr=False)
    builtin_off: bool = False    # встроенные инструменты не предлагать (шлюз их не принял, метка NO_TOOLS)
    #: в диалоге сработал «Защищённый источник» MCP (`chats.protected_used`, читает `_read`; ставит `_protect`):
    #: аргументы со ссылками (mcp_client.has_url) — отказ mcp_client.URL_REFUSED без вызова
    protected: bool = False
    history_end: int = 0
    recovery: str | None = None
    compacted: bool = False
    #: токены ответа `{in, out, cached, reasoning}` — сумма по кругам с инструментами (служебные круги не входят)
    applied_parameters: dict = field(default_factory=dict)
    usage: dict = field(default_factory=dict)
    reported_tokens: int | None = None  # накопленный расход вместе с текущим кругом (событие SSE `usage`)
    gen_sec: float | None = None     # время генерации: по кругам от первого фрагмента до конца потока; не было — None
    spent_ms: int = 0                # время хода до паузы (продолжение прибавляет своё; ожидание человека не в счёт)
    began: float = field(default_factory=lambda: clock.NOW())
    #: части ответа (`run_part`, chat_parts): сколько запущено, была ли часть в идущем круге, номер идущей (None — ход
    #: сам), её срок и признак ответа по частям (срок PARTS_TOTAL_SEC)
    parts: int = 0
    part_round: bool = False
    part: int | None = None
    part_deadline: float = math.inf
    long: bool = False
    #: id media картинок результатов MCP идущего круга — модели одним сообщением после всех `tool` (`_flush_images`)
    round_images: list = field(default_factory=list)

    @property
    def content(self) -> str:
        return self.answer.text

    @content.setter
    def content(self, value: str) -> None:
        self.answer = core.TurnText(value)

    def metrics(self) -> dict:
        """Токены и время ответа — для `_finish` и события `done`."""
        return core.chat_metrics(self.applied_parameters, self.usage, self.gen_sec, self.spent_ms, clock.NOW() - self.began)

    def _report_tokens(self, usage: dict) -> None:
        total = core.token_report(self.usage, usage, self.reported_tokens)
        if total is not None:
            self.reported_tokens = total
            self.put("usage", {"tokens": total})

    def waited(self) -> "float | None":
        """Секунды ожидания карты для страницы; не ждём — None."""
        return None if self.card_wait is None else clock.NOW() - self.card_wait[0]

    def _card_gateway(self) -> bool:
        """503 значит «карта занята» только у шлюза студии: srvllm и s06 (у облака — отказ его словами)."""
        return self.conn.kind == "srvllm" or self.conn.s06

    def _card_free(self) -> None:
        """Шлюз принял запрос: ожидание карты кончилось — страница прячет плашку (`wait {}`)."""
        if self.card_wait is not None:
            self.card_wait = None
            self.fresh = True
            self.put("wait", None)

    async def _wait_card(self) -> "str | None":
        """503 шлюза: событие `wait {seconds}` и пауза RETRY_SEC; итог — слова ошибки (ждём дольше WAIT_MAX_SEC)
        или None — повторить запрос. Срок не идёт, пока карту держит своё распознавание пользователя
        (`ocr.holding`: его скан, снимок перевода) — её освободит его конец; срок ответа пауза не съедает."""
        import ocr
        now = clock.NOW()
        wait = core.turn_card_wait(self.card_wait, now, ocr.holding(self.user_id), chat_limits.WAIT_MAX_SEC)
        if wait is None:
            chat_limits.log.info("чат %s: ответ %s — карта занята дольше срока", self.chat_id[:8], self.message_id[:8])
            self.card_wait = None
            return chat_limits.CARD_BUSY.format(chat_limits.WAIT_MAX_SEC // 60)
        if self.card_wait is None:
            chat_limits.log.info("чат %s: ответ %s — жду карту", self.chat_id[:8], self.message_id[:8])
        self.card_wait, seconds = wait
        self.fresh = True
        self.put("wait", {"seconds": round(seconds), "card": card.info("chat", self.message_id)})
        await clock.SLEEP(chat_limits.RETRY_SEC)
        self.deadline += clock.NOW() - now
        self.part_deadline += clock.NOW() - now      # и срок идущей части
        return None

    async def _free_images(self) -> None:
        """Первый 503 локальной модели: release моделей картинок (Lustify, FLUX держат карту арендой до 10 минут
        после генерации), как перед переводом и озвучкой, — но только когда карта занята, а не перед каждым
        ходом: тёплый Lustify без нужды не выгружается. Итог не важен: идущую генерацию release не оборвёт (409),
        её дождётся `_wait_card`."""
        chat_limits.log.info("чат %s: ответ %s — освобождаю модели картинок", self.chat_id[:8], self.message_id[:8])
        await images.free_models(self.conn)

    def put(self, kind: str, data) -> None:
        if self.listening:
            self.queue.put_nowait((kind, data))

    async def _pings(self) -> None:
        while True:
            self.fresh = False
            await clock.SLEEP(chat_limits.PING_SEC)
            if not self.fresh:
                self.put("ping", None)

    def _save(self) -> None:
        """Идущий ответ — в базу не чаще SAVE_SEC: текст, рассуждение и его секунды."""
        if query := core.turn_checkpoint(self, clock.NOW(), chat_limits.SAVE_SEC):
            state.DB.execute(*query)

    def _delta(self, text: str) -> None:
        self.answer.append(text)
        self.fresh = True
        self.put("delta", text)
        self._save()

    def thought_out(self) -> "tuple[str | None, float | None]":
        """Рассуждение для базы и страницы: (текст, секунды с идущим отрезком); не было или скрыто — (None, None)."""
        return core.turn_thought(self, clock.NOW)

    def _think_end(self) -> None:
        """Отрезок рассуждения кончился (пошёл текст ответа, кончился круг): его секунды — в сумму."""
        core.turn_thought_end(self, clock.NOW)

    def _over(self, words: str) -> str:
        chat_limits.log.info("чат %s: ответ %s — рассуждение сверх предела", self.chat_id[:8], self.message_id[:8])
        return words

    def _think(self, piece: str) -> "str | None":
        """Кусок рассуждения модели; итог — слова ошибки (предел) или None. Видно — текстом в `reasoning` и
        событием `think` (первый кусок отрезка — нового круга или после текста — через пустую строку); сверх
        REASONING_MAX — обрезано: кнопка включена — ответ остановлен, у модели без кнопки — пометка REASONING_CUT,
        дальше рассуждение не идёт и не хранится, а ответ дочитывается. Кнопка выключена (`thinking is False`) —
        текст не идёт и не хранится, только `think {}` не чаще THINK_EVERY_SEC; сверх STRAY_MAX знаков — петля."""
        action, shown = core.thought_fragment(self, piece, clock.NOW(), chat_limits, sections.is_local)
        if action == "loop":
            return self._over(chat_limits.LOOPED)
        if action == "skip":
            return None
        if action == "pulse":
            self.fresh = True
            self.put("think", None)
            return None
        if action == "cut":
            chat_limits.log.info("чат %s: ответ %s — рассуждение обрезано", self.chat_id[:8], self.message_id[:8])
        if shown:
            self.fresh = True
            self.put("think", shown)
        if action == "stop":
            return self._over(chat_limits.THINK_LONG)
        self._save()
        return None

    def _request(self, offer: bool) -> list[dict]:
        """Сообщения запроса: с tools — к системному сообщению (chat_system.base) дописаны записки Studio
        (кусок 4: WEB_NOTE, chat_system.MCP_NOTE); блок MCP (кусок 5, `mcp_rules`) — во всех кругах хода;
        копией, история (`self.messages`) не меняется."""
        return core.turn_request_messages(self, offer, web.specs, chat_limits, chat_system.MCP_NOTE)

    def _fit(self, step: dict) -> dict:
        """Освободить место для нового результата за счёт ранних результатов этого ответа. Если его всё равно
        мало, обрезать новый результат с CUT_CONTEXT; при остатке меньше 500 знаков — ошибка NO_ROOM."""
        return core.turn_fit_result(self, step, chat_limits)

    def _compact_tool_results(self, budget: int, *, offer: bool) -> int:
        """Сократить только текст сообщений tool, от старых к новым. Сохранённые шаги и пары вызовов не меняются.
        У завершённых ходов результаты уже свёрнуты в обычные сообщения `compose`. Итог — токены запроса."""
        return core.compact_tools(self.messages, self._request(offer), self.ratio, self.spec_size, budget,
                                  chat_core.HISTORY_RESULT_CHARS, chat_core.TOOL_CONTEXT_CUT)

    async def _round(self, payload: dict, offer: bool, builtin_only: bool = False, *,
                     silent: bool = False, part: bool = False) -> "tuple[str | None, str | None, list[chat_context.ToolCall], str]":
        """Один запрос к модели потоком: (слова ошибки или None, finish_reason, вызовы инструментов по
        `index`, текст круга). Текст идёт пользователю дельтами (`_delta`). Отказ 400 о tools, когда запрос
        впервые несёт tools (`offer`), — модель или шлюз их не умеют: NO_WEB_TOOLS (vLLM: «"auto" tool choice
        requires…», LiteLLM называет `tools`); в запросе только встроенные инструменты (`builtin_only`) — 400 со
        словом tool или признаком отказа profiles.REJECTED даёт TOOLS_REFUSED: повтор без них (_read_model);
        400 по длине контекста (CONTEXT_REFUSED) — конец TOO_LONG (сжатие или слова — в _read_model);
        отвергнутый уровень рассуждения или параметр профиля — profiles.refusal; прочий 400 (картинка) — словами
        шлюза. Подключение через Cleaner (`conn.routed`) — тот же запрос в шлюз Cleaner (`cleaner_route.stream`):
        контекст диалога, веб-инструменты без восстановления (`_held`), id запроса Cleaner — в
        `messages.cleaner_request`; отказ самого Cleaner — его словами (`cleaner_route.words`), обхода нет.
        Запрос просит `usage` потока (`stream_options`), пока шлюз явно его не отверг: получатель в NO_USAGE и тот же
        запрос один раз без параметра. `usage` круга (последний непустой
        кусок) и время генерации — в ответ (`usage`, `gen_sec`; служебный круг `silent` — нет), знаки на токен —
        `note_usage`. Круг части (`part`, chat_parts) — как `silent`: текст, рассуждение и `messages.cleaner_request`
        ответа не пишутся, но предел текста — ANSWER_MAX, а `usage` и время входят в ответ; срок части — `part_deadline`;
        рассуждение круга части сверх STRAY_MAX (кнопка выключена) или REASONING_MAX — ошибка части (chat_parts.LOOPED,
        chat_parts.THINK_LONG), ход идёт дальше."""
        import chat_parts
        if self.mcp_model_sid is not None:
            return await self._mcp_round(payload, silent=silent, part=part)
        if protected_policy.dialog(self.user_id, self.chat_id) and not protected_policy.api_model_trusted(self.conn):
            return chat_limits.PROTECTED_OUT, None, [], ""
        stream = core.ChatRound(silent, part, chat_limits, chat_parts, upstream.DEPLOYMENT_DOWN)
        calls, usage = core.ToolCalls(), {}
        routed = self.conn.routed
        recipient = connections.chat_recipient(self.conn, self.model)
        send_usage, sent = core.usage_payload(payload, chat_limits.NO_USAGE, self.conn.id, recipient)
        timeout = httpx.Timeout(chat_limits.STREAM_READ_SEC, connect=30)
        try:
            if routed:
                if self.cleaner_chat is None:
                    self.cleaner_chat = await cleaner_route.context(self.conn, "chat", self.chat_id)
                chat_records._mark_routed(self.conn, self.chat_id)    # подготовка завершена, далее отправка истории в Cleaner
                opened = cleaner_route.stream(self.conn, "/chat/completions", remote=self.cleaner_chat,
                                              hold=self._held(), json=sent, timeout=timeout)
            else:
                opened = upstream.stream(self.conn, "POST", connections.chat_url(self.conn), json=sent,
                                         timeout=timeout)
            async with opened as r:
                if routed and r.status_code == 200 and not (silent or part):
                    self._cleaner_request(r)
                if r.status_code != 200:
                    await r.aread()
                    own = cleaner_route.refusal(r) if routed else None
                    if routed and own is None and not (silent or part):    # ошибка провайдера: запрос до него дошёл
                        self._cleaner_request(r)
                    if own is not None:                         # отказ самого Cleaner: провайдер запроса не получил
                        chat_limits.log.info("чат %s: ответ %s — ход через Cleaner: код %d", self.chat_id[:8], self.message_id[:8],
                                 r.status_code)
                        if r.status_code == 404 and own[0] == "chat":       # контекст удалили в Cleaner
                            cleaner_route.forget(self.conn, "chat", self.chat_id)
                            self.cleaner_chat = None
                        return cleaner_route.words(r), None, [], ""
                    if r.status_code == 503 and self._card_gateway() and not upstream.deployment_failure(r):
                        return None, chat_limits.BUSY, [], ""
                    if send_usage and chat_context._usage_refused(r):
                        core.refused_usage(chat_limits.NO_USAGE, self.conn.id, recipient, chat_limits.CONTEXT_KEEP)
                        chat_limits.log.info("чат %s: ответ %s — подключение %d не приняло stream_options", self.chat_id[:8],
                                 self.message_id[:8], self.conn.id)
                        return await self._round(payload, offer, builtin_only, silent=silent, part=part)
                    if r.status_code == 400:
                        reason, words, ending = core.round_refusal(self, r.text, offer, builtin_only, profiles, chat_limits)
                        if reason == "length":
                            chat_limits.log.info("чат %s: ответ %s — шлюз отказал по длине контекста", self.chat_id[:8],
                                                 self.message_id[:8])
                        elif reason == "effort":
                            chat_limits.log.info("чат %s: ответ %s — подключение не приняло уровень рассуждения",
                                                 self.chat_id[:8], self.message_id[:8])
                        elif reason == "profile":
                            chat_limits.log.info("чат %s: ответ %s — подключение не приняло параметр профиля",
                                                 self.chat_id[:8], self.message_id[:8])
                        if reason is not None:
                            return words, ending, [], ""
                    return upstream.gateway_error(r, self.conn), None, [], ""
                self._card_free()
                async for line in r.aiter_lines():
                    # срок части или всего ответа в круге части — ошибка части; пометку срока ставит сам ход
                    if part and clock.NOW() > min(self.deadline, self.part_deadline):
                        return chat_parts.TIME, None, [], stream.text
                    if clock.NOW() > self.deadline:
                        return self._cut_time(), None, [], stream.text
                    done, error = stream.feed(line, self, calls, usage, clock.NOW)
                    if error is not None:
                        return error, None, [], stream.text
                    if done:
                        break
        except HTTPException as exc:                 # контекст Cleaner не получен (cleaner_route.context)
            return _http_message(exc), None, [], stream.text
        except upstream.UpstreamRefused as e:
            if routed and e.reason not in ("changed", "token"):   # отказ адресу самого Cleaner
                return cleaner_route.UNLISTED, None, [], stream.text
            return upstream.refused_words(e, self.conn), None, [], stream.text
        except httpx.TimeoutException:
            if routed:
                return f"Cleaner не ответил за {chat_limits.STREAM_READ_SEC} с", None, [], stream.text
            return f"шлюз не ответил за {chat_limits.STREAM_READ_SEC} с", None, [], stream.text
        except httpx.HTTPError as e:
            if routed and isinstance(e, httpx.ConnectError):
                return cleaner_route.DOWN, None, [], stream.text
            if routed:
                return f"связь с Cleaner оборвалась: {type(e).__name__}", None, [], stream.text
            return f"шлюз недоступен: {type(e).__name__}", None, [], stream.text
        finally:
            self._think_end()
            if not silent and stream.started is not None:
                self.gen_sec = (self.gen_sec or 0.0) + clock.NOW() - stream.started
        if usage:
            if not silent:                               # расход ответа: сумма по кругам
                core.accumulate_usage(self.usage, usage)
            if (chars := chat_context.request_chars(sent)) is not None:
                chat_context.note_usage(self.conn, self.model, chars, usage)
        if stream.ending == "abort":
            return chat_limits.MODEL_ABORTED, None, [], stream.text
        return core.dialog_end_round(stream.ending, calls.finish(), stream.text, None, chat_context.ToolCall)

    def _short_reasoning(self, payload):
        if self.conn is not None and self.thinking is not None and sections.is_local(self.conn, self.model):
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        return payload

    def _recovery(self, stage):
        if self.recovery != stage:
            self.recovery = stage
            self.put("recovery", {"stage": stage})

    def _answer_limit_too_big(self) -> bool:
        return core.turn_output_full(self.params, self.limit, chat_limits.RESERVE_TOKENS)

    async def _compact(self, specs, force: bool = False):
        """Сжать только завершённые старые ходы, оставив запрос и вызовы текущего хода целиком. `force` — шлюз
        отказал по длине (`TOO_LONG`): сжать всё до сообщения хода (`history_end`) без проверки «и так помещается»;
        сжимать нечего — TOO_LONG_WORDS."""
        plan = core.TurnCompaction(self, specs, force, chat_limits, mcp_sections.chat_message_limit)
        if not plan.needed:
            return plan.error
        ids = []
        if self.user_message_id is not None:
            chat_core.compose(self.chat_id, self.user_message_id, self.model, ids=ids)
        selected = plan.select(self, ids, chat_limits, lambda i: chat_core._last_skill(self.chat_id, ids[i - 2][-1]))
        if selected is None:
            return plan.error
        boundary, rate, messages, selected_ids = selected
        turns, seed, kept = chat_core._for_summary(self.chat_id, self.user_message_id, messages, selected_ids)
        batch = chat_summary_plan._summary_plan(turns, self.limit, rate, mcp_tool=self.mcp_model_tool, seed=seed)
        summary, words = await self._summarize(*batch, seed) if batch is not None else (None, None)
        if summary is None:
            self._recovery(None)
            return plan.failure(words, self.limit, chat_context._too_big, chat_limits.TOO_LONG_WORDS)
        summary = self._retain_summary(summary, seed, turns)
        self.messages = core.compacted_dialog(self.messages, boundary, chat_core._summary_head(summary, kept))
        self.history_end -= boundary - 1
        upto = ids[boundary - 2][-1]
        state.DB.execute("UPDATE chats SET summary = ?, summary_upto = ?, summary_at = ? WHERE id = ?",
                         (summary, upto, clock.NOW(), self.chat_id))
        chat_limits.log.info("чат %s: ответ %s — пересказ сохранён до %s", self.chat_id[:8], self.message_id[:8], upto[:8])
        self._recovery(None)
        return None

    def _retain_summary(self, summary, seed, turns):
        if self.protected or self.conn and self.conn.routed:
            return summary
        limit = int(chat_limits.SUMMARY_TOKENS * self.ratio)
        if self.mcp_model_tool and not core.summary_layout_fits(mcp_sections.chat_text_layout(self.mcp_model_tool), limit):
            return summary
        row = state.DB.execute("SELECT protected_used FROM chats WHERE id=? AND user_id=?",
                               (self.chat_id, self.user_id)).fetchone()
        if row is None or row[0]:
            return summary
        attachments, first = core.turn_retain_queries(self.chat_id, self.user_id)
        documents = {chat_core._document(f, None).rstrip("\n") for f in state.DB.execute(*attachments)}
        first_user = state.DB.execute(*first).fetchone()
        opening = chat_skills.human(first_user) if first_user is not None else ""
        return chat_handoff.retain(summary, seed, turns, limit, documents, opening)

    async def _summarize(self, transcript: str, batch: int, seed: str) -> "tuple[str | None, str | None]":
        """Пересказ расшифровки партиями: первая получает прежний пересказ `seed`, каждая следующая — итог
        прежней. Годен ответ с `ending` `stop` или `length` (оборванный по длине пересказ лучше никакого) и
        непустым текстом. Итог — (пересказ, None) или (None, слова): 503 шлюза — SUMMARY_BUSY, отказ модели — его
        слова, пустой или оборванный ответ — None. Партия — знаки окна по отношению хода (`ratio`, `_summary_plan`)."""
        self._recovery("summary")
        batches = core.SummaryBatches(transcript, batch, seed, int(chat_limits.SUMMARY_TOKENS * self.ratio))
        while item := batches.next(chat_limits):
            openai = self.conn is not None and capabilities.profile(self.conn) == "openai"
            thinking = self.mcp_model_sid is not None and mcp_sections.chat_controls(self.mcp_model_tool)["thinking_ok"]
            model = model_options.api_id(self.conn, "chat", self.model)
            payload = self._short_reasoning(core.summary_request(*item, model, openai, thinking, chat_limits))
            error, ending, _, text = await self._round(payload, False, silent=True)
            if failure := batches.accept(error, ending, text, chat_limits):
                return failure
        return batches.summary, None

    def _continue(self, partial):
        if self.recovery == "continue" and not partial:
            return
        core.continue_request(self.messages, partial, chat_limits.CONTINUE_NOTE)
        self._recovery("continue")

    def _held(self) -> list[str]:
        """Инструменты, чьи аргументы Cleaner отдаёт с заменами (`X-Cleaner-Hold-Tools`): «Интернет» хода (`web.NAMES`
        включённых видов) и веб-инструменты MCP (пометка «интернет»): поиск уходит без настоящих данных."""
        return core.held_tools(web.NAMES, self.tools, self.mcp.open_world if self.mcp else ())

    def _cleaner_request(self, response: httpx.Response) -> None:
        """id запроса Cleaner этого круга — у ответа «<чат Cleaner>/<запрос>»; последний круг перезаписывает прежний."""
        found = response.headers.get(cleaner_route.REQUEST_HEADER, "")
        if self.cleaner_chat and core.cleaner_identifier(found, 64):
            state.DB.execute("UPDATE messages SET cleaner_request = ? WHERE id = ?",
                             (cleaner_route.request_value(self.cleaner_chat, found, self.conn), self.message_id))

    def _cut_time(self) -> str:
        """Срок ответа (STREAM_TOTAL_SEC, у ответа по частям — PARTS_TOTAL_SEC) вышел: пометка в текст, слова ошибки."""
        self.answer.append(chat_limits.CUT_TIME_PARTS if self.long else chat_limits.CUT_TIME)
        return chat_limits.TIME_WORDS

    def _web_on(self) -> bool:
        """«Интернет» диалога ещё включён (кнопку могли нажать посреди ответа, диалог — удалить), защищённый
        источник в нём не срабатывал и флажок «Веб только через Cleaner» ход пускает (`cleaner_route.web_allowed`)."""
        row = state.DB.execute("SELECT web, protected_used FROM chats WHERE id = ?", (self.chat_id,)).fetchone()
        return row is not None and bool(row[0]) and not row[1] and cleaner_route.web_allowed(self.conn)

    def _protect(self) -> None:
        """Вызов дошёл до защищённого источника (`mcp_client.Tools.reached_protected`, итог любой): «Интернет»
        диалога выключен и больше не включается (`chats.protected_used`), веб-инструменты не предлагаются и в этом
        ходе, личная память не пишется (chat_tools.MEMORY_PROTECTED)."""
        state.DB.execute("UPDATE chats SET protected_used = 1, web = 0 WHERE id = ?", (self.chat_id,))
        self.protected, self.tools = True, []
        self.mcp.lock()
        chat_limits.log.info("чат %s: ответ %s — защищённый источник, «Интернет» выключен", self.chat_id[:8], self.message_id[:8])

    async def _tools(self, calls: "list[chat_context.ToolCall]", text: str) -> "str | object | None":
        """Вызовы круга: в историю — сообщение модели с ними, затем исполнение (`_calls`)."""
        # битые аргументы — не назад в запрос: vLLM их разбирает и ответил бы 400
        self.messages.append(core.tool_message(calls, text, len(self.steps), web.args_of))
        return await self._calls(calls, 0)

    async def _calls(self, calls: "list[chat_context.ToolCall]", start: int) -> "str | object | None":
        """Вызовы круга по порядку, `start` — номер первого в круге: событие `tool`, шаг в `steps` и в базу, ответ
        модели `role: tool` (и вызову без исполнения: id пар должны сойтись). Сверх CALLS_PER_ROUND — шаг TOO_MANY;
        «Интернет» выключили — шаг WEB_OFF, и tools дальше не идут. Инструмент MCP, чей вызов требует подтверждения
        (`mcp_sources.confirm_needed`; не тот, что подтвердила эта пауза), и `ask_user` (chat_tools) ставят ход на
        паузу (chat_pending.pause): итог PAUSED, остальные вызовы круга ждут в payload. Вызов, уже исполненный в этом
        ответе с теми же аргументами (`seen`), — шаг `duplicate` без исполнения и подтверждения, модели — DUPLICATE.
        После защищённого источника (`protected`) вызов любого инструмента со ссылкой в аргументах — шаг
        mcp_client.URL_REFUSED без вызова; вызов, дошедший до него, выключает «Интернет» (`_protect`).
        Итог — слова ошибки ответа (срок вышел), PAUSED или None."""
        import chat_parts
        import chat_pending
        import chat_tools
        import mcp_files
        positions = core.tool_positions(calls, start)     # run_part не занимает место среди CALLS_PER_ROUND
        for i, (c, n) in enumerate(zip(calls, positions, strict=True)):
            if not self.protected and protected_policy.dialog(self.user_id, self.chat_id):
                self._protect()
            if self.part is not None and clock.NOW() > min(self.deadline, self.part_deadline):   # внутри части — её
                # ошибка (и по сроку части), пометку срока ответа ставит ход
                return chat_parts.TIME
            if clock.NOW() > self.deadline:
                return self._cut_time()
            self.rest, self.index = calls[i + 1:], n
            kind = web.NAMES.get(c.name, "unknown")
            key = self._seen_key(c)
            blocked = core.turn_call_guard(self, c, key, kind, (web.args_of, mcp_client.has_url), chat_tools.KIND_OF,
                                           (chat_pending.GONE, mcp_client.URL_REFUSED, chat_parts.NEEDS_CONFIRM))
            if blocked is not None:
                step = blocked
            elif self.mcp and c.name in self.mcp.calls:
                hint = self.mcp.confirm_hint(c.name)
                event, step, ask = core.turn_mcp_action(self, c, n, hint, mcp_sources.confirm_needed, web.args_of, chat_limits)
                if ask is not None:
                    view = core.turn_confirm_view(*ask, chat_pending.arguments_view(c.arguments), hint)
                    await chat_pending.pause(self, "confirm", c, view)
                    return chat_limits.PAUSED
                self.put("tool", event)
                try:
                    if step is None:
                        contract = self.confirmed_contract if c is self.confirmed else None
                        step = chat_records._sane_strings(await self.mcp.call(c.name, c.arguments, confirmed_contract=contract))
                        if "error" not in step:
                            self.seen.add(key)          # вызов уже состоялся, даже если его результат не помещается
                        step = self._fit(step)
                finally:                             # дошёл до защищённого источника — отметка при любом исходе
                    if not self.protected and self.mcp.reached_protected():
                        self._protect()
                await mcp_files.keep_results(self, step)
            elif (c.name == "run_part" and self.part is None and not self.builtin_off
                    and chat_tools.parts_offered(self.chat_id)):
                held, self.round_images = self.round_images, []   # картинки части — в её запросе, не в круге хода
                step = await chat_parts.run(self, c)
                self.round_images = held
            elif c.name in chat_tools.NAMES and not self.builtin_off:
                # событие на каждый шаг встроенного, как у MCP: счётчик вызовов строки состояния «Чата» (п. 16)
                event, step = core.turn_builtin_action(c.name, chat_tools.KIND_OF[c.name], n, chat_limits)
                self.put("tool", event)
                if step is None:
                    step = await chat_tools.call(self, c)
                    if self.paused:
                        return chat_limits.PAUSED
                    step = core.turn_fit_builtin(c.name, step, self._fit)
            else:
                event, step = core.turn_web_action(self, c, kind, n, web, chat_limits)
                if event is not None:
                    self.put("tool", event)
                    primary = self.mcp.search if self.mcp and self.mcp.web_search_name is not None else None
                    step = self._fit(await web.call(c.name, c.arguments, lambda: web.exa_key(self.user_id),
                                                    self.tools, self.known, primary_search=primary,
                                                    web_on=self._web_on, page_cache=self.page_cache))
                    self.known |= web.found_links(step)
            images = core.turn_record_call(step, self.seen, key)  # MCP отмечен до проверки контекста
            if images:
                await self._result_images(step, images)
            self._step(step)
            core.turn_tool_response(self, c, step, chat_core._for_model)
        await self._flush_images()
        return None

    async def _result_images(self, step: dict, images: list) -> None:
        """Картинки результата MCP (`mcp_client.Tools.call`, ключ `images`) — вложениями ответа (`attachments`,
        `<инструмент>-<n>.png`), не больше RESULT_IMAGES_MAX на ответ; негодная — мимо. `step["pictures"]` — сколько
        сохранено. Модели, что видит картинки (`_sees_images`), id файлов копятся в `round_images` — кроме шага,
        ставшего ошибкой (`_fit`: NO_ROOM): результата модель не получила, картинки остаются только под ответом."""
        import mcp_files
        saved = []
        stem = core.turn_image_name(step)
        sees = chat_core._sees_images(self.conn, self.model) and "error" not in step
        have = state.DB.execute("SELECT count(*) FROM attachments WHERE message_id = ? AND kind = 'image'",
                                (self.message_id,)).fetchone()[0]
        for data, _ in images:
            if have >= chat_limits.RESULT_IMAGES_MAX:
                break
            try:
                picture = await asyncio.to_thread(normalize_image, core.base64_data(data))
            except ValueError:                      # не base64 (binascii.Error) или не картинка (UploadError)
                continue
            name = f"{stem}-{have + 1}.png"
            try:
                media_id = await media.save_async(self.user_id, picture, "image/png", name, thumb=True)
            except (OSError, media.StorageError) as e:
                chat_limits.log.warning("чат %s: картинка результата не сохранена (%s)", self.chat_id[:8], type(e).__name__)
                break
            state.DB.execute("INSERT INTO attachments(id, user_id, message_id, kind, name, media_id, chars, created)"
                             " VALUES (?, ?, ?, 'image', ?, ?, 0, ?)",
                             (uuid.uuid4().hex, self.user_id, self.message_id, name, media_id, clock.NOW()))
            saved.append((name, media_id))
            have += 1
            if sees:
                self.round_images.append(media_id)
        if saved and not self.protected:
            from chat_project_files import save_chat_results

            try:
                with state.transaction():
                    save_chat_results(self.user_id, self.chat_id, saved, server_id=step.get("sid"))
            except (HTTPException, sqlite3.Error):
                step["artifact_store_warning"] = mcp_files.RESULT_COPY_FAILED
        step["pictures"] = len(saved)
        chat_limits.log.info("чат %s: ответ %s — картинок результата %d", self.chat_id[:8], self.message_id[:8], len(saved))

    async def _flush_images(self) -> None:
        """Картинки результатов круга (`round_images`) — модели одним сообщением user после всех `tool` круга, в
        пределах `_max_images`; шара недоступна — картинки мимо, ответ идёт."""
        if not self.round_images:
            return
        ids, self.round_images = self.round_images, []
        self.messages.append(core.result_images(ids, chat_limits.RESULT_IMAGES_NOTE))
        try:
            self.messages = await chat_core.fill_photos(self.chat_id, self.user_id, self.messages, self.photos)
        except OSError as e:
            self.messages.pop()
            chat_limits.log.warning("чат %s: картинки результата не прочитались (%s)", self.chat_id[:8], type(e).__name__)
            return
        chat_core._cap_images(self.messages, chat_core._max_images(self.conn, self.model))

    def _polls(self, c: "chat_context.ToolCall") -> bool:
        """Инструмент MCP с пометкой опроса (`_meta["studio/poll"]`, `mcp_sources.hints`): статус долгого задания —
        законный повтор, его тот же вызов исполняется снова."""
        hint = self.mcp.confirm_hint(c.name) if self.mcp else None
        return bool(hint and hint["poll"])

    def _seen_key(self, c: "chat_context.ToolCall") -> str:
        """Ключ вызова для `seen`: sha256 имени и аргументов (JSON с сортировкой ключей). Инструмент MCP — по
        серверу и имени инструмента: продолжение после паузы может назвать функцию иначе (`mcp_client.tool_name`
        нумерует совпадения по порядку набора)."""
        args = web.args_of(c.arguments or "{}")
        return core.stream_call_key(c, self.mcp.calls if self.mcp else {}, args)

    async def _resume(self) -> "str | object | None":
        """Продолжение после паузы: вызов, на котором она стояла, — по ответу пользователя («Запустить» — исполнить
        без нового вопроса; отказ и ответ на вопрос — шаг словами, chat_pending.resume_step), затем оставшиеся вызовы
        круга. Инструменты MCP — по серверу и имени (`targets` паузы): каталог продолжения мог пронумеровать иначе,
        а доступ, «Интернет» и выключение — убрать инструмент из набора: тогда шаг chat_pending.GONE без вызова.
        Картинки payload хранит ссылкой (photo_refs): файлы читаются заново, пропавший — пометкой (fill_photos)."""
        import chat_parts
        import chat_pending
        r = self.resume
        core.turn_resume_state(self, r)
        if self.parts > 0:
            chat_parts.extend(self)
        try:
            self.messages = await chat_core.fill_photos(self.chat_id, self.user_id, self.messages, self.photos)
        except OSError as e:
            chat_limits.log.warning("чат %s: вложение не прочиталось (%s)", self.chat_id[:8], type(e).__name__)
            return chat_limits.STORAGE
        calls = core.turn_resume_tools(self, r, self.mcp.calls if self.mcp else {}, chat_context.ToolCall)
        if r["action"] == "run":
            return await self._calls(calls, r["index"])
        step = chat_pending.resume_step(r["kind"], r["action"], r["answer"], r["view"])
        self.seen.add(self._seen_key(calls[0]))      # отказ и ответ — тоже результат: повтор не спросит снова
        self._step(step)
        core.turn_tool_response(self, calls[0], step, chat_core._for_model)
        return await self._calls(calls[1:], r["index"] + 1)

    def _step(self, step: dict) -> None:
        """Шаг ответа — в `steps` и сразу в `messages.tools`; в журнал — только вид и итог. Шаг, уже лежащий в `steps`
        (тот же объект: шаг части получает итог), — только запись. Внутри части шаг хранится копией с `"part": n` и
        пустым `text` (ключ нужен прежнему compose при откате): следующим ходам итог идёт шагом самой части."""
        encoded, source = core.chat_step(self.steps, self._encoded_steps, step, self.part)
        state.DB.execute("UPDATE messages SET tools = ? WHERE id = ? AND status = 'streaming'",
                         (encoded, self.message_id))
        if source is not None:
            self.put("source", source)
        chat_limits.log.info("чат %s: ответ %s — шаг %s: %s", self.chat_id[:8], self.message_id[:8], step["kind"],
                 "ошибка" if "error" in step else "заметка" if "note" in step else "ok")

    async def _mcp_round(self, payload, *, silent, part):
        import chat_parts
        deadline = min(self.deadline, self.part_deadline) if part else self.deadline
        try:
            async with asyncio.timeout(max(0, deadline - clock.NOW())):
                messages = await chat_core.fill_photos(self.chat_id, self.user_id, payload["messages"], self.photos)
                if (protected_policy.dialog(self.user_id, self.chat_id)
                        and not protected_policy.mcp_model_trusted(mcp_client.row(self.user_id, self.mcp_model_sid))):
                    return chat_limits.PROTECTED_OUT, None, [], ""
                started = clock.NOW()
                text, ending, usage, reply = await mcp_sections.ask_chat(
                    self.user_id, self.mcp_model_sid, self.model, messages,
                    target=self.mcp_model_target, tool=self.mcp_model_tool,
                    options=payload, continuing=self.recovery == "continue", accepted=self._card_free)
        except HTTPException as exc:
            if isinstance(exc.detail, dict) and exc.detail.get("code") == "queue_full":
                return None, chat_limits.BUSY, [], ""
            return _http_message(exc), None, [], ""
        except TimeoutError:
            return (chat_parts.TIME if part else self._cut_time()), None, [], ""
        except OSError as exc:
            chat_limits.log.warning("чат %s: вложение не прочиталось (%s)", self.chat_id[:8], type(exc).__name__)
            return chat_limits.STORAGE, None, [], ""
        text = core.dialog_mcp_usage(self, text, usage, reply, silent, started, clock.NOW)
        too_long, thought = core.mcp_thought(reply, silent, part, chat_limits.REASONING_MAX)
        if too_long:
            return chat_parts.THINK_LONG, None, [], ""
        if thought is not None:
            error = self._think(thought)
            self._think_end()
            if error is not None:
                return error, None, [], ""
        delta, error = core.mcp_delta(text, len(self.answer), silent, part, chat_limits)
        if delta:
            self._delta(delta)
        if error is not None:
            return error, None, [], ""
        if ending == "abort":
            return chat_limits.MODEL_ABORTED, None, [], text
        calls = core.ToolCalls()
        if not core.reply_calls(calls, reply):
            raise mcp_client.refused("Слишком много данных в вызовах инструментов")
        # Older servers return a complete text block without a finish_reason.
        return core.dialog_end_round(ending, calls.finish(), text, self.recovery == "continue", chat_context.ToolCall)

    async def _read(self) -> str | None:
        """Инструменты выбранных MCP (mcp_client.Tools.discover), затем ответ модели. Сервер, что не ответил, —
        шаг-ошибка с его именем (событие `tool` с `skipped`: страница перечитает ответ, не крутя плашку); ответ
        идёт с остальными инструментами."""
        import mcp_files
        self.mcp = mcp_client.Tools(self.user_id, self.chat_id, self.mcp_ids, explicit=self.mcp_explicit,
                                    conn=self.conn, model=self.model)
        self.protected = protected_policy.dialog(self.user_id, self.chat_id)
        if self.protected and self.conn is not None and not protected_policy.api_model_trusted(self.conn):
            return chat_limits.PROTECTED_OUT
        if self.protected:
            self.tools = []
        try:
            if self.conn is None or not self.conn.cleaner:
                await self.mcp.discover()
                self.tools = self.mcp.adopt_search(self.tools)
                # продолжение после паузы: эти шаги ответ уже записал до неё
                skipped = core.mcp_skipped_steps(self.mcp.failed, self.mcp.notes, ()) if self.resume is None else ()
                for event, step in skipped:
                    self.put("tool", event)
                    self._step(step)
                # файлы диалога на серверы с пометкой `studio/chat-files` и согласием (mcp_files.sync)
                notes, steps = ([], []) if self.conn is not None and self.conn.routed else await mcp_files.sync(self, self.mcp.found)
                for event, step in core.mcp_skipped_steps((), (), steps) if self.resume is None else ():
                    self.put("tool", event)
                    self._step(step)
                self.mcp_rules = chat_system.mcp_block(self.mcp.instructions, notes)
            return await self._read_model()
        except HTTPException as exc:
            return _http_message(exc)
        finally:
            if self.mcp_model_sid is not None:
                self._recovery(None)
            await self.mcp.close()

    async def _read_model(self) -> str | None:
        """Ответ модели до конца; итог — слова ошибки или None. Конец — `[DONE]` или `finish_reason`:
        поток, кончившийся без них (обрыв, HTML с кодом 200, пустой ответ), — ошибка, а не готовый
        ответ. Предел длины модели допускает ограниченное продолжение. При исчерпании попыток, объёма (ANSWER_MAX)
        или срока (STREAM_TOTAL_SEC) прочитанное сохраняется с пометкой. С `tools` — круги: круг принёс
        структурные вызовы и кончился любым признаком, кроме `length` и обрыва (None), — студия их исполняет и
        зовёт модель снова; текстовый `<tool_call>` разбирается только у локальной модели и не через Cleaner; после
        tool_rounds кругов запрос без tools. Срок — один на весь ответ: проверяется и перед каждым кругом и вызовом.
        Последний круг кончился вызовами, которые уже не исполнялись, или `finish_reason: tool_calls` без вызовов —
        и без текста: ошибка NO_ANSWER, а не пустой ответ."""
        import chat_tools
        if self.conn is not None and self.conn.cleaner:
            try:
                async with asyncio.timeout(chat_limits.STREAM_TOTAL_SEC):
                    async for kind, data in cleaner.events(self.cleaner_preview):
                        raw, error = core.turn_cleaner_piece(self, kind, data, chat_limits)
                        if raw is not None:
                            state.DB.execute("UPDATE messages SET cleaner_raw = ? WHERE id = ?", (raw, self.message_id))
                            self.put("cleaner", {"raw": raw})
                        if error is not None:
                            return error
                return None
            except HTTPException as exc:
                return _http_message(exc)
            except (httpx.HTTPError, upstream.UpstreamRefused):
                return "Связь с Cleaner оборвалась: сохранена полученная часть"
            except TimeoutError:
                return self._cut_time()
        self.deadline = clock.NOW() + chat_limits.STREAM_TOTAL_SEC
        key = (self.conn.id, self.model) if self.conn is not None else None
        if key is None:
            self.builtin_off = not mcp_sections.chat_controls(self.mcp_model_tool)["mcp_ok"]
        elif clock.NOW() - chat_limits.NO_TOOLS.get(key, -math.inf) < chat_limits.NO_TOOLS_SEC:
            self.builtin_off = True
        rounds = core.TurnRounds(chat_context.tool_rounds())
        core.round_history(self)
        if self.resume is not None:
            error = await self._resume()
            if error is chat_limits.PAUSED:
                return None
            if error is not None:
                return error
            if self.answer.needs_space():   # текст до паузы и продолжение — не слитно
                self._delta("\n\n")
        while True:
            if clock.NOW() > self.deadline:
                return self._cut_time()
            if self.tools and not self._web_on():         # выключили на последнем вызове круга — круг без tools
                self.tools = []
            extra = web.specs(self.tools) + (self.mcp.specs if self.mcp else [])
            builtin = [] if self.builtin_off else chat_tools.specs(self)
            specs, first, builtin_only = rounds.offer(self, extra, builtin)
            offer = bool(specs)
            if error := await self._compact(specs):
                return error
            if self.limit is not None and self.rounds:
                self._compact_tool_results(self.limit - chat_limits.RESERVE_TOKENS, offer=offer)
            payload = core.round_request(self, specs, model_options.api_id(self.conn, "chat", self.model),
                                         sections.is_local, bool(rounds.retries), mcp_sections.CHAT_MAX_OUTPUT)
            if payload is None:
                return chat_limits.TOO_LONG_WORDS
            error, ending, calls, text = await self._round(payload, first, builtin_only=builtin_only)
            if error is not None:
                return error
            action, words, cache = rounds.accept(self, ending, chat_limits, sections.is_local)
            if action == "stop":
                return words
            if action == "retry":
                continue
            if action == "compact":
                if error := await self._compact(specs, force=True):
                    return error
                continue
            if action == "release":
                await self._free_images()
                continue
            if action == "wait":
                error = await self._wait_card()
                if error is not None:
                    return error
                continue
            if cache:
                core.no_tools_cache(chat_limits.NO_TOOLS, key, clock.NOW(), chat_limits.NO_TOOLS_SEC, chat_limits.CONTEXT_KEEP)
                chat_limits.log.info("чат %s: ответ %s — шлюз не принял встроенные инструменты", self.chat_id[:8],
                         self.message_id[:8])
            if action == "continue":
                self._continue(text)
                continue
            continuing = self.recovery == "continue"
            self._recovery(None)
            # вызов текстом — только у локальной модели и никогда через Cleaner: замены получают только структурные
            if offer and not calls:
                cleaned, calls = self._fallback_calls(text, ending)
                if calls:
                    self.answer.replace_tail(len(text), cleaned)
                    text, self.fresh = cleaned, True
                    self.put("replace", {"text": self.content})
                    self._save()
            # структурный вызов — при любом признаке конца, кроме обрыва (`length`: вызов мог прийти не весь)
            before = core.round_tools(self, offer, calls, ending)
            if before is None:
                break
            error = await self._tools(calls, text)
            core.round_count(self, calls, before)
            if error is chat_limits.PAUSED:
                return None
            if error is not None:
                return error
            if text and not text[-1].isspace():          # текст до вызовов и ответ — не слитно
                self._delta("\n\n")
        return core.turn_completion(self, ending, calls, text, continuing, chat_limits)

    def _fallback_calls(self, text: str, ending) -> "tuple[str, list[chat_context.ToolCall]]":
        if not core.round_text_calls(self, text, ending, sections.is_local):
            return text, []
        return chat_context._text_calls(text)

    async def _await_scans(self) -> str | None:
        """Ход со сканом: ждать документы раз в SCAN_POLL_SEC (событие `ocr` — при смене страниц без слоя),
        затем — пока раннер распознавания освобождает карту (ocr.idle), и только тогда контекст (compose,
        фото, дата) и предел модели. Итог — слова ошибки (документ не распознан, не помещается) или None.
        Отмена хода (не остановка службы) отменяет ждущие в очереди документы, идущий дорабатывает."""
        import ocr
        chat_limits.log.info("чат %s: ответ %s — жду скан (%d док.)", self.chat_id[:8], self.message_id[:8], len(self.scans))
        query = core.turn_scan_query(self.scans)
        deadline = clock.NOW() + chat_limits.SCAN_IDLE_SEC
        try:
            while True:
                rows = state.DB.execute(*query).fetchall()
                failure = core.turn_scan_failure(rows, len(self.scans), chat_limits.SCAN_FAILED)
                if failure is not None:
                    chat_limits.log.info("чат %s: ответ %s — скан не распознан", self.chat_id[:8], self.message_id[:8])
                    # слова — и в ответ: человек ушёл, пока скан распознаётся (compose ответ-ошибку не берёт)
                    self.content = failure
                    return self.content
                deadline, ready = core.turn_scan_progress(self, ocr.progress(self.scans), rows, deadline, ocr.idle,
                                                          clock.NOW, chat_limits.SCAN_IDLE_SEC)
                if ready:
                    break
                if clock.NOW() >= deadline:
                    self.content = f"{chat_limits.SCAN_FAILED}: истекло время ожидания распознавания"
                    return self.content
                await clock.SLEEP(chat_limits.SCAN_POLL_SEC)
        except asyncio.CancelledError:
            # «Остановить» ответа отменяет только ждущие в очереди документы; идущий дорабатывает — распознанное
            # уже стоило минут карты, и «Ответить заново» возьмёт его текст. Остановка службы: документы прервёт
            # ocr.stop
            if not self.shutdown:
                for scan_id in self.scans:
                    row = state.DB.execute("SELECT state FROM scans WHERE id = ?", (scan_id,)).fetchone()
                    if row is not None and row["state"] == "queued":
                        await ocr.request_cancel(self.user_id, scan_id)
            raise
        finally:
            self.scan_state = None
        self.cut, _ = chat_context._excerpt_plan(self.user_id, self.chat_id, self.user_message_id, self.model,
                                    chat_core._max_images(self.conn, self.model), self.system, self.limit,
                                    bool(knowledge.chat_kbs(self.user_id, self.chat_id)),
                                    vectors=knowledge.vectors_for(self.conn, protected=protected_policy.dialog(
                                        self.user_id, self.chat_id)), ratio=self.ratio, extra=self.spec_size)
        if self.tools:
            self.known = chat_context._known_links(self.chat_id)
        return await self._context()

    async def _context(self) -> str | None:
        """Контекст хода в потоке (`_turn_context`): знания, предел, фото. Итог — слова ошибки (не помещается,
        хранилище) или None."""
        found = []
        try:
            self.messages = await chat_context._turn_context(self.user_id, self.chat_id, self.user_message_id, self.model,
                                                self.conn, self.system, self.limit, self.cut, self.knowledge_cache,
                                                self.photos, ratio=self.ratio, extra=self.spec_size, found=found,
                                                mcp_model=self.mcp_model_sid is not None)
        except HTTPException as exc:
            return _http_message(exc)
        except OSError as e:
            chat_limits.log.warning("чат %s: вложение не прочиталось (%s)", self.chat_id[:8], type(e).__name__)
            return chat_limits.STORAGE
        step = chat_context._knowledge_step(found)
        if step is not None:                         # события нет: шаг придёт с перечитанным диалогом
            self._step(step)
        return None

    async def run(self) -> None:
        pings = asyncio.create_task(self._pings())
        error = None
        try:
            if self.scans:
                error = await self._await_scans()
            elif self.search:
                error = await self._context()
            if error is None:
                error = await self._read()
            status = "done" if error is None else "error"
        except asyncio.CancelledError:               # кнопка «стоп», «Не ждать» или остановка службы
            status, error = core.turn_cancelled(self.shutdown, self.gave_up, chat_limits.GAVE_UP)
        except Exception as e:                       # noqa: BLE001 — ответ не должен висеть
            status, error = "error", f"сбой службы: {type(e).__name__}"
        finally:
            pings.cancel()
        self.card_wait = None
        thought = self.thought_out()
        metrics = self.metrics()
        try:
            try:
                finished = await chat_records._finish_answer(self.user_id, self.message_id, self.chat_id,
                                                self.content + (chat_limits.INTERRUPTED if self.shutdown else ""), status,
                                                *thought, error=error if status == "error" else None, **metrics)
            except HTTPException as e:
                status, error = "error", e.detail.get("message", chat_limits.STORAGE) if isinstance(e.detail, dict) else chat_limits.STORAGE
                finished = chat_records._finish(self.message_id, self.chat_id, self.content, status, *thought, error=error, **metrics)
            if finished and status != "stopped" and not self.shutdown and not self.paused:
                chat_context._answered(self, status)
        except Exception as e:                       # noqa: BLE001 — ответ не должен остаться в STREAMS
            status, error = "error", f"сбой службы: {type(e).__name__}"
            chat_limits.log.warning("чат %s: ответ %s — итог не записан (%s)", self.chat_id[:8], self.message_id[:8],
                        type(e).__name__)
        finally:
            if chat_limits.STREAMS.get(self.message_id) is self:
                del chat_limits.STREAMS[self.message_id]
        chat_limits.log.info("чат %s: ответ %s — %s", self.chat_id[:8], self.message_id[:8], status)
        self.put(*core.turn_dispatch_result(status, error, thought[1], metrics))


def _sse(event: str, data: dict) -> str:
    return core.stream_sse(event, data)


def _session_open(digest: str) -> bool:
    """Сессия студии жива, учётка включена и «Чат» не заперт — как их видит `auth.guard` (без продления)."""
    row = state.DB.execute("SELECT u.disabled, s.expires FROM sessions s"
                           " JOIN users u ON u.id = s.user_id WHERE s.digest = ?", (digest,)).fetchone()
    return (row is not None and not row["disabled"] and row["expires"] > clock.NOW()
            and not lock_policy.locked(digest, "chat"))


async def _events(st: StreamTask, user_message_id: str, digest: "str | None" = None):
    """События SSE хода из очереди ответа; глушит очередь, когда поток закрылся, — `_EventStream`. Свою сессию
    (`digest`) поток сверяет на каждом пинге и на событиях не чаще CHECK_SEC: вышли, учётку отключили, сессия
    истекла или «Чат» заперт — `closed`, и поток кончается (ответ дочитывается и сохраняется, как при уходе
    клиента; страница перечитает диалог через обычные проверки входа и блокировки)."""
    yield _sse("turn", {"user_message_id": user_message_id, "assistant_message_id": st.message_id})
    feed = core.ChatFeed(clock.NOW(), chat_limits.CHECK_SEC)
    while True:
        kind, data = await st.queue.get()
        result = feed.accept(kind, data, clock.NOW(), digest, _session_open)
        if result is None:
            chat_limits.log.info("чат %s: поток ответа %s закрыт — сессия", st.chat_id[:8], st.message_id[:8])
            yield _sse("closed", {})
            return
        frame, finished = result
        yield frame
        if finished:
            return


class _EventStream(StreamingResponse):
    """Поток SSE хода. Закрылся (клиент ушёл, ответ кончился) — очередь ответа больше не пополняется,
    и глушит её сам ответ, а не finally генератора: отмена может застать ответ в `send` (генератор так и
    стоял бы на yield до сборщика мусора) или ещё до первого куска (тела генератора не было вовсе)."""

    def __init__(self, st: StreamTask, user_message_id: str, digest: "str | None" = None):
        super().__init__(_events(st, user_message_id, digest), media_type="text/event-stream",
                         headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        self.st = st

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.st.listening = False
            self.st.queue = asyncio.Queue()              # непрочитанное — прочь
            await self.body_iterator.aclose()           # генератор без finally: отмена не мешает


async def _ended(user_message_id: str, answer_id: str, status: str):
    """Поток SSE хода, чей ответ кончился до запроса к модели (остановлен, пока ход читал фото)."""
    yield _sse("turn", {"user_message_id": user_message_id, "assistant_message_id": answer_id})
    yield _sse("done", {"status": status, "usage": None, "gen_ms": None, "total_ms": None})
