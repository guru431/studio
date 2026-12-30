"""Выполнение хода и события SSE."""
import chat_context
import chat_core
import chat_limits
import chat_records
import chat_summary_plan
from studio_native import core, execute
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from image_upload import normalize_image
import asyncio
import card
import cleaner_client as cleaner
import cleaner_route
import clock
import connections
import httpx
import images
import lock_policy
import mcp_client
import mcp_sections
import mcp_sources
import media
import profiles
import protected_policy
import state
import upstream
import web


def _http_message(exc: HTTPException) -> str:
    return core.dialog_gateway_message(exc.detail)


class StreamTask(core.ChatTask):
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

    async def _wait_card(self) -> "str | None":
        """503 шлюза: событие `wait {seconds}` и пауза RETRY_SEC; итог — слова ошибки (ждём дольше WAIT_MAX_SEC)
        или None — повторить запрос. Срок не идёт, пока карту держит своё распознавание пользователя
        (`ocr.holding`: его скан, снимок перевода) — её освободит его конец; срок ответа пауза не съедает."""
        import ocr
        now = clock.NOW()
        failure = core.stream_wait_card(self, now, ocr.holding(self.user_id), chat_limits, card.info)
        if failure is not None:
            return failure
        await clock.SLEEP(chat_limits.RETRY_SEC)
        self._after_card_wait(now)
        return None

    async def _free_images(self) -> None:
        """Первый 503 локальной модели: release моделей картинок (Lustify, FLUX держат карту арендой до 10 минут
        после генерации), как перед переводом и озвучкой, — но только когда карта занята, а не перед каждым
        ходом: тёплый Lustify без нужды не выгружается. Итог не важен: идущую генерацию release не оборвёт (409),
        её дождётся `_wait_card`."""
        chat_limits.log.info("чат %s: ответ %s — освобождаю модели картинок", self.chat_id[:8], self.message_id[:8])
        await images.free_models(self.conn)

    async def _pings(self) -> None:
        while True:
            self.fresh = False
            await clock.SLEEP(chat_limits.PING_SEC)
            if not self.fresh:
                self.put("ping", None)

    async def _round(self, payload: dict, offer: bool, builtin_only: bool = False, *,
                     silent: bool = False, part: bool = False) -> "tuple[str | None, str | None, list[chat_context.ToolCall], str]":
        """Один запрос к модели потоком: (слова ошибки или None, finish_reason, вызовы инструментов по
        `index`, текст круга). Текст идёт пользователю дельтами (`_delta`). Отказ 400 о tools, когда запрос
        впервые несёт tools (`offer`), — модель или шлюз их не умеют: NO_WEB_TOOLS (vLLM: «"auto" tool choice
        requires…», LiteLLM называет `tools`); в запросе только встроенные инструменты (`builtin_only`) — 400 со
        словом tool или признаком отказа profiles.REJECTED даёт TOOLS_REFUSED: повтор без них (_read_model);
        400 по длине контекста — конец TOO_LONG (сжатие или слова — в _read_model);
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
                    refusal = core.chat_gateway_refusal(self, r, (routed, silent, part), (offer, builtin_only),
                                                        recipient, (cleaner_route, upstream, profiles),
                                                        (chat_limits, (send_usage, chat_context._usage_refused)))
                    if refusal is None:
                        return await self._round(payload, offer, builtin_only, silent=silent, part=part)
                    return refusal
                self._card_free()
                async for line in r.aiter_lines():
                    done, error = stream.feed_checked(line, self, calls, usage, clock.NOW)
                    if error is not None:
                        return error, None, [], stream.text
                    if done:
                        break
        except HTTPException as exc:                 # контекст Cleaner не получен (cleaner_route.context)
            return _http_message(exc), None, [], stream.text
        except (upstream.UpstreamRefused, httpx.HTTPError) as exc:
            words = core.chat_gateway_failure(self, exc, routed, chat_limits.STREAM_READ_SEC,
                                               (cleaner_route, upstream, httpx))
            return words, None, [], stream.text
        finally:
            stream.finish(self, clock.NOW)
        return core.stream_round_result(self, stream, usage, sent, silent, calls,
                                        (chat_context.note_usage, chat_context.ToolCall, chat_limits.MODEL_ABORTED))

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
        upto = core.dialog_update_summary(state.DB, self, boundary, ids, summary,
                                          chat_core._summary_head(summary, kept), clock.NOW)
        chat_limits.log.info("чат %s: ответ %s — пересказ сохранён до %s", self.chat_id[:8], self.message_id[:8], upto[:8])
        self._recovery(None)
        return None

    async def _summarize(self, transcript: str, batch: int, seed: str) -> "tuple[str | None, str | None]":
        """Пересказ расшифровки партиями: первая получает прежний пересказ `seed`, каждая следующая — итог
        прежней. Годен ответ с `ending` `stop` или `length` (оборванный по длине пересказ лучше никакого) и
        непустым текстом. Итог — (пересказ, None) или (None, слова): 503 шлюза — SUMMARY_BUSY, отказ модели — его
        слова, пустой или оборванный ответ — None. Партия — знаки окна по отношению хода (`ratio`, `_summary_plan`)."""
        return await execute(core.chat_summary_batches(self, transcript, batch, seed))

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
        batch = core.ChatCalls(calls, start)
        result = None
        while (operation := batch.advance(self, calls, result)) is not None:
            result = await operation
        return batch.error

    async def _call_mcp(self, call, key, step, contract):
        return await execute(core.chat_call_mcp(self, call, key, step, contract))

    async def _call_web(self, call, primary):
        return await web.call(call.name, call.arguments, lambda: web.exa_key(self.user_id), self.tools, self.known,
                              primary_search=primary, web_on=self._web_on, page_cache=self.page_cache)

    async def _result_images(self, step: dict, images: list) -> None:
        """Картинки результата MCP (`mcp_client.Tools.call`, ключ `images`) — вложениями ответа (`attachments`,
        `<инструмент>-<n>.png`), не больше RESULT_IMAGES_MAX на ответ; негодная — мимо. `step["pictures"]` — сколько
        сохранено. Модели, что видит картинки (`_sees_images`), id файлов копятся в `round_images` — кроме шага,
        ставшего ошибкой (`_fit`: NO_ROOM): результата модель не получила, картинки остаются только под ответом."""
        pictures = core.ChatPictures(state.DB, self, step, chat_limits.RESULT_IMAGES_MAX)
        for data, _ in images:
            name = pictures.name()
            if name is None:
                break
            try:
                picture = await asyncio.to_thread(normalize_image, core.base64_data(data))
            except ValueError:
                continue
            try:
                media_id = await media.save_async(self.user_id, picture, "image/png", name, thumb=True)
            except (OSError, media.StorageError) as e:
                chat_limits.log.warning("чат %s: картинка результата не сохранена (%s)", self.chat_id[:8], type(e).__name__)
                break
            pictures.record(state.DB, self, name, media_id, clock.NOW())
        pictures.finish(state.DB, self, step, chat_limits)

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
        calls, start = core.chat_resume_calls(self, r, chat_context.ToolCall, chat_pending.resume_step, chat_core._for_model)
        return await self._calls(calls, start)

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
        response = text, ending, usage, reply
        handlers = clock.NOW, chat_context.ToolCall, chat_parts.THINK_LONG
        result = core.stream_mcp_result(self, response, (silent, part, started), core.ToolCalls(), chat_limits, handlers)
        if result is None:
            raise mcp_client.refused("Слишком много данных в вызовах инструментов")
        return result

    async def _read(self) -> str | None:
        """Инструменты выбранных MCP (mcp_client.Tools.discover), затем ответ модели. Сервер, что не ответил, —
        шаг-ошибка с его именем (событие `tool` с `skipped`: страница перечитает ответ, не крутя плашку); ответ
        идёт с остальными инструментами."""
        return await execute(core.chat_read_answer(self))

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
        if self.conn is not None and self.conn.cleaner:
            try:
                async with asyncio.timeout(chat_limits.STREAM_TOTAL_SEC):
                    async for kind, data in cleaner.events(self.cleaner_preview):
                        error = core.stream_cleaner_update(state.DB, self, kind, data, chat_limits)
                        if error is not None:
                            return error
                return None
            except HTTPException as exc:
                return _http_message(exc)
            except (httpx.HTTPError, upstream.UpstreamRefused):
                return "Связь с Cleaner оборвалась: сохранена полученная часть"
            except TimeoutError:
                return self._cut_time()
        rounds = core.ChatLoop(self)
        result = None
        while (operation := rounds.advance(self, result)) is not None:
            result = await operation
        return rounds.error

    async def _await_scans(self) -> str | None:
        """Ход со сканом: ждать документы раз в SCAN_POLL_SEC (событие `ocr` — при смене страниц без слоя),
        затем — пока раннер распознавания освобождает карту (ocr.idle), и только тогда контекст (compose,
        фото, дата) и предел модели. Итог — слова ошибки (документ не распознан, не помещается) или None.
        Отмена хода (не остановка службы) отменяет ждущие в очереди документы, идущий дорабатывает."""
        return await execute(core.chat_await_scans(self))

    async def _context(self) -> str | None:
        """Контекст хода в потоке (`_turn_context`): знания, предел, фото. Итог — слова ошибки (не помещается,
        хранилище) или None."""
        return await execute(core.chat_stream_context(self))

    async def run(self) -> None:
        await execute(core.chat_run_stream(self))


_sse = core.stream_sse


def _session_open(digest: str) -> bool:
    """Сессия студии жива, учётка включена и «Чат» не заперт — как их видит `auth.guard` (без продления)."""
    return core.dialog_session_open(state.DB, digest, clock.NOW, lock_policy.locked)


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
            self.st.disconnect()
            await self.body_iterator.aclose()           # генератор без finally: отмена не мешает


async def _ended(user_message_id: str, answer_id: str, status: str):
    """Поток SSE хода, чей ответ кончился до запроса к модели (остановлен, пока ход читал фото)."""
    yield _sse("turn", {"user_message_id": user_message_id, "assistant_message_id": answer_id})
    yield _sse("done", {"status": status, "usage": None, "gen_ms": None, "total_ms": None})
