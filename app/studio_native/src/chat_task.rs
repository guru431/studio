//! Состояние одного ответа, включая продолжение с паузы и дочерние части.
//! Методы передают ожидания в тот же цикл asyncio. Между ожиданиями
//! задача изменяется синхронно. Вызовы с обратным обращением к задаче используют
//! Bound<Self>, чтобы не удерживать заимствование во время записи шага или события.
use crate::async_task::{Task, Value};
use crate::chat_context::{chat_await_scans, chat_stream_context};
use crate::chat_execution::{chat_call_mcp, log};
use crate::chat_run::{chat_read_answer, chat_run_stream};
use crate::conversation_flows::rounds::{
    chat_compact_history, chat_drive_calls, chat_flush_pictures, chat_ping_loop, chat_resume_tools,
    chat_save_pictures, chat_wait_card,
};
use crate::conversation_services::stream::{
    chat_call_web, chat_free_images, chat_model_round, chat_model_stream, chat_send_tools,
};
use crate::dialog_event_rules::{
    dialog_card_accepted, dialog_recovery_event, dialog_short_reasoning, dialog_tool_polls,
};
use crate::dialog_queries_live::dialog_checkpoint;
use crate::dialog_streaming::{dialog_can_search, dialog_protect, dialog_store_request};
use crate::requests::continue_request;
use crate::response::chat_metrics;
use crate::sqlite::Obj;
use crate::stream_delivery::{
    stream_delta, stream_reasoning, stream_report, stream_retain_summary, stream_step,
};
use crate::stream_round::{held_tools, stream_call_key, summary_request};
use crate::tool_context::compact_tools;
use crate::turn_controls::{turn_fit_result, turn_request_messages};
use crate::turn_cycles::{chat_summary_batches, round_text_calls};
use crate::turn_text::{TurnText, turn_output_full, turn_thought, turn_thought_end};
use pyo3::class::{PyTraverseError, PyVisit};
use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyclass(module = "studio_native._core", subclass, get_all, set_all)]
pub(super) struct ChatTask {
    user_id: i64,
    chat_id: String,
    message_id: String,
    conn: Py<PyAny>,
    model: String,
    messages: Py<PyList>,
    mcp_model_sid: Option<i64>,
    mcp_model_target: Py<PyAny>,
    mcp_model_tool: Py<PyAny>,
    answer: Py<TurnText>,
    queue: Py<PyAny>,
    listening: bool,
    task: Py<PyAny>,
    fresh: bool,
    saved: f64,
    deadline: f64,
    shutdown: bool,
    tools: Py<PyAny>,
    mcp: Py<PyAny>,
    mcp_ids: Py<PyAny>,
    mcp_explicit: Py<PyAny>,
    mcp_rules: Py<PyString>,
    limit: Option<i64>,
    ratio: f64,
    spec_size: usize,
    forced: bool,
    steps: Py<PyList>,
    _encoded_steps: Py<PyList>,
    known: Py<PyDict>,
    thinking: Option<bool>,
    reasoning: Py<TurnText>,
    reasoning_sec: f64,
    think_from: Option<f64>,
    reasoning_cut: bool,
    stray: usize,
    thought: f64,
    // До завершения OCR и поиска messages может быть пуст. Кэш общий для всех кругов.
    scans: Py<PyAny>,
    user_message_id: Option<String>,
    cut: Py<PySet>,
    search: bool,
    knowledge_cache: Py<PyDict>,
    page_cache: Py<PyDict>,
    scan_state: Py<PyAny>,
    cleaner_preview: Py<PyAny>,
    cleaner_chat: Option<String>,
    // У карты раздельные часы для страницы и для срока с вычетом своего OCR.
    card_wait: Option<(f64, f64)>,
    gave_up: bool,
    freed: bool,
    params: Py<PyDict>,
    sampling: Py<PyDict>,
    system: Py<PyString>,
    resume: Py<PyAny>,
    paused: Option<String>,
    rounds: usize,
    seen: Py<PySet>,
    rest: Py<PyList>,
    index: usize,
    // Разрешение действует для того же объекта вызова, не для повторно выданного id.
    confirmed: Py<PyAny>,
    confirmed_contract: Py<PyAny>,
    gone: Py<PyList>,
    photos: Py<PyDict>,
    builtin_off: bool,
    protected: bool,
    history_end: i64,
    recovery: Option<String>,
    compacted: bool,
    applied_parameters: Py<PyDict>,
    usage: Py<PyDict>,
    reported_tokens: Py<PyAny>,
    gen_sec: Option<f64>,
    spent_ms: i64,
    began: f64,
    parts: usize,
    part_round: bool,
    part: Option<usize>,
    part_deadline: f64,
    long: bool,
    round_images: Py<PyList>,
}

fn now(py: Python<'_>) -> PyResult<f64> {
    py.import("clock")?.call_method0("NOW")?.extract()
}

fn database(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}

fn execute(py: Python<'_>, operation: Task) -> PyResult<Value> {
    py.import("studio_native")?
        .call_method1("execute", (operation,))
        .map(Bound::unbind)
}

#[pymethods]
impl ChatTask {
    #[new]
    #[pyo3(signature=(user_id, chat_id, message_id, conn, model, messages, *args, **kwargs))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        py: Python<'_>,
        user_id: i64,
        chat_id: String,
        message_id: String,
        conn: Py<PyAny>,
        model: String,
        messages: Py<PyList>,
        args: &Bound<'_, PyTuple>,
        kwargs: Option<&Dict<'_>>,
    ) -> PyResult<Self> {
        // Порядок полей конструктора сохранён для возобновления и автономного пересказа.
        // Изменяемые значения по умолчанию принадлежат только этому ответу.
        let mut positional = args.iter();
        let options = kwargs
            .map(|kw| kw.copy())
            .transpose()?
            .unwrap_or_else(|| PyDict::new(py));
        let list = || PyList::empty(py).unbind();
        let dict = || PyDict::new(py).unbind();
        let empty = || PyString::new(py, "").unbind();
        macro_rules! fields {
            ($($name:ident: $default:expr,)+) => {
                Self {
                    user_id, chat_id, message_id, conn, model, messages, _encoded_steps: list(),
                    $($name: if let Some(value) = positional.next() {
                        value.extract()?
                    } else if let Some(value) = options.get_item(stringify!($name))? {
                        options.del_item(stringify!($name))?;
                        value.extract()?
                    } else {
                        $default
                    },)+
                }
            };
        }
        let task = fields! {
            mcp_model_sid: None,
            mcp_model_target: py.None(),
            mcp_model_tool: py.None(),
            answer: Py::new(py, TurnText::new(""))?,
            queue: py.import("asyncio")?.call_method0("Queue")?.unbind(),
            listening: true,
            task: py.None(),
            fresh: false,
            saved: 0.,
            deadline: f64::INFINITY,
            shutdown: false,
            tools: list().into_any(),
            mcp: py.None(),
            mcp_ids: list().into_any(),
            mcp_explicit: list().into_any(),
            mcp_rules: empty(),
            limit: None,
            ratio: py.import("chat_limits")?.getattr("DEFAULT_RATIO")?.extract()?,
            spec_size: 0,
            forced: false,
            steps: list(),
            known: dict(),
            thinking: None,
            reasoning: Py::new(py, TurnText::new(""))?,
            reasoning_sec: 0.,
            think_from: None,
            reasoning_cut: false,
            stray: 0,
            thought: f64::NEG_INFINITY,
            scans: list().into_any(),
            user_message_id: None,
            cut: PySet::empty(py)?.unbind(),
            search: false,
            knowledge_cache: dict(),
            page_cache: dict(),
            scan_state: py.None(),
            cleaner_preview: py.None(),
            cleaner_chat: None,
            card_wait: None,
            gave_up: false,
            freed: false,
            params: dict(),
            sampling: dict(),
            system: empty(),
            resume: py.None(),
            paused: None,
            rounds: 0,
            seen: PySet::empty(py)?.unbind(),
            rest: list(),
            index: 0,
            confirmed: py.None(),
            confirmed_contract: py.None(),
            gone: list(),
            photos: dict(),
            builtin_off: false,
            protected: false,
            history_end: 0,
            recovery: None,
            compacted: false,
            applied_parameters: dict(),
            usage: dict(),
            reported_tokens: py.None(),
            gen_sec: None,
            spent_ms: 0,
            began: now(py)?,
            parts: 0,
            part_round: false,
            part: None,
            part_deadline: f64::INFINITY,
            long: false,
            round_images: list(),
        };
        if positional.next().is_some() || !options.is_empty() {
            return Err(PyTypeError::new_err(
                "unexpected or repeated stream task argument",
            ));
        }
        Ok(task)
    }

    /// 503 шлюза: событие `wait {seconds}` и пауза RETRY_SEC; итог — слова ошибки (ждём дольше WAIT_MAX_SEC)
    /// или None — повторить запрос. Срок не идёт, пока карту держит своё распознавание пользователя
    /// (`ocr.holding`: его скан, снимок перевода) — её освободит его конец; срок ответа пауза не съедает.
    fn _wait_card(slf: Py<Self>, py: Python<'_>) -> PyResult<Value> {
        execute(py, chat_wait_card(slf.into_any()))
    }

    /// Первый 503 локальной модели: release моделей картинок (Lustify, FLUX держат карту арендой до 10 минут
    /// после генерации), как перед переводом и озвучкой, — но только когда карта занята, а не перед каждым
    /// ходом: тёплый Lustify без нужды не выгружается. Итог не важен: идущую генерацию release не оборвёт (409),
    /// её дождётся `_wait_card`.
    fn _free_images(slf: Py<Self>, py: Python<'_>) -> PyResult<Value> {
        execute(py, chat_free_images(slf.into_any()).discard_result())
    }

    fn _pings(slf: Py<Self>, py: Python<'_>) -> PyResult<Value> {
        execute(py, chat_ping_loop(slf.into_any()).discard_result())
    }

    /// Один запрос к модели потоком: (слова ошибки или None, finish_reason, вызовы инструментов по
    /// `index`, текст круга). Текст идёт пользователю дельтами (`_delta`). Отказ 400 о tools, когда запрос
    /// впервые несёт tools (`offer`), — модель или шлюз их не умеют: NO_WEB_TOOLS (vLLM: «"auto" tool choice
    /// requires…», LiteLLM называет `tools`); в запросе только встроенные инструменты (`builtin_only`) — 400 со
    /// словом tool или признаком отказа profiles.REJECTED даёт TOOLS_REFUSED: повтор без них (_read_model);
    /// 400 по длине контекста — конец TOO_LONG (сжатие или слова — в _read_model);
    /// отвергнутый уровень рассуждения или параметр профиля — profiles.refusal; прочий 400 (картинка) — словами
    /// шлюза. Подключение через Cleaner (`conn.routed`) — тот же запрос в шлюз Cleaner (`cleaner_route.stream`):
    /// контекст диалога, веб-инструменты без восстановления (`_held`), id запроса Cleaner — в
    /// `messages.cleaner_request`; отказ самого Cleaner — его словами (`cleaner_route.words`), обхода нет.
    /// Запрос просит `usage` потока (`stream_options`), пока шлюз явно его не отверг: получатель в NO_USAGE и тот же
    /// запрос один раз без параметра. `usage` круга (последний непустой
    /// кусок) и время генерации — в ответ (`usage`, `gen_sec`; служебный круг `silent` — нет), знаки на токен —
    /// `note_usage`. Круг части (`part`, chat_parts) — как `silent`: текст, рассуждение и `messages.cleaner_request`
    /// ответа не пишутся, но предел текста — ANSWER_MAX, а `usage` и время входят в ответ; срок части — `part_deadline`;
    /// рассуждение круга части сверх STRAY_MAX (кнопка выключена) или REASONING_MAX — ошибка части (chat_parts.LOOPED,
    /// chat_parts.THINK_LONG), ход идёт дальше.
    #[pyo3(signature=(payload,offer,builtin_only=false,*,silent=false,part=false))]
    fn _round(
        slf: Py<Self>,
        py: Python<'_>,
        payload: Value,
        offer: bool,
        builtin_only: bool,
        silent: bool,
        part: bool,
    ) -> PyResult<Value> {
        execute(
            py,
            chat_model_round(
                py,
                slf.into_any(),
                payload,
                (offer, builtin_only),
                (silent, part),
            )?,
        )
    }

    /// Сжать только завершённые старые ходы, оставив запрос и вызовы текущего хода целиком. `force` — шлюз
    /// отказал по длине (`TOO_LONG`): сжать всё до сообщения хода (`history_end`) без проверки «и так помещается»;
    /// сжимать нечего — TOO_LONG_WORDS.
    #[pyo3(signature=(specs,force=false))]
    fn _compact(slf: Py<Self>, py: Python<'_>, specs: Value, force: bool) -> PyResult<Value> {
        execute(py, chat_compact_history(slf.into_any(), specs, force))
    }

    /// Пересказ расшифровки партиями: первая получает прежний пересказ `seed`, каждая следующая — итог
    /// прежней. Годен ответ с `ending` `stop` или `length` (оборванный по длине пересказ лучше никакого) и
    /// непустым текстом. Итог — (пересказ, None) или (None, слова): 503 шлюза — SUMMARY_BUSY, отказ модели — его
    /// слова, пустой или оборванный ответ — None. Партия — знаки окна по отношению хода (`ratio`, `_summary_plan`).
    fn _summarize(
        slf: Py<Self>,
        py: Python<'_>,
        transcript: String,
        batch: usize,
        seed: String,
    ) -> PyResult<Value> {
        execute(
            py,
            chat_summary_batches(slf.into_any(), transcript, batch, seed),
        )
    }

    /// Вызовы круга: в историю — сообщение модели с ними, затем исполнение (`_calls`).
    fn _tools(slf: Py<Self>, py: Python<'_>, calls: Py<PyList>, text: Value) -> PyResult<Value> {
        execute(py, chat_send_tools(slf.into_any(), calls, text))
    }

    /// Вызовы круга по порядку, `start` — номер первого в круге: событие `tool`, шаг в `steps` и в базу, ответ
    /// модели `role: tool` (и вызову без исполнения: id пар должны сойтись). Сверх CALLS_PER_ROUND — шаг TOO_MANY;
    /// «Интернет» выключили — шаг WEB_OFF, и tools дальше не идут. Инструмент MCP, чей вызов требует подтверждения
    /// (`mcp_sources.confirm_needed`; не тот, что подтвердила эта пауза), и `ask_user` (chat_tools) ставят ход на
    /// паузу (chat_pending.pause): итог PAUSED, остальные вызовы круга ждут в payload. Вызов, уже исполненный в этом
    /// ответе с теми же аргументами (`seen`), — шаг `duplicate` без исполнения и подтверждения, модели — DUPLICATE.
    /// После защищённого источника (`protected`) вызов любого инструмента со ссылкой в аргументах — шаг
    /// mcp_client.URL_REFUSED без вызова; вызов, дошедший до него, выключает «Интернет» (`_protect`).
    /// Итог — слова ошибки ответа (срок вышел), PAUSED или None.
    fn _calls(slf: Py<Self>, py: Python<'_>, calls: Py<PyList>, start: usize) -> PyResult<Value> {
        execute(py, chat_drive_calls(slf.into_any(), calls, start))
    }

    fn _call_mcp(
        slf: Py<Self>,
        py: Python<'_>,
        call: Value,
        key: Value,
        step: Value,
        contract: Value,
    ) -> PyResult<Value> {
        execute(py, chat_call_mcp(slf.into_any(), call, key, step, contract))
    }

    fn _call_web(slf: Py<Self>, py: Python<'_>, call: Value, primary: Value) -> PyResult<Value> {
        execute(py, chat_call_web(slf.into_any(), call, primary))
    }

    /// Картинки результата MCP (`mcp_client.Tools.call`, ключ `images`) — вложениями ответа (`attachments`,
    /// `<инструмент>-<n>.png`), не больше RESULT_IMAGES_MAX на ответ; негодная — мимо. `step["pictures"]` — сколько
    /// сохранено. Модели, что видит картинки (`_sees_images`), id файлов копятся в `round_images` — кроме шага,
    /// ставшего ошибкой (`_fit`: NO_ROOM): результата модель не получила, картинки остаются только под ответом.
    fn _result_images(
        slf: Py<Self>,
        py: Python<'_>,
        step: Py<PyDict>,
        images: Value,
    ) -> PyResult<Value> {
        execute(
            py,
            chat_save_pictures(slf.into_any(), step, images).discard_result(),
        )
    }

    /// Картинки результатов круга (`round_images`) — модели одним сообщением user после всех `tool` круга, в
    /// пределах `_max_images`; шара недоступна — картинки мимо, ответ идёт.
    fn _flush_images(slf: Py<Self>, py: Python<'_>) -> PyResult<Value> {
        execute(py, chat_flush_pictures(slf.into_any()).discard_result())
    }

    /// Продолжение после паузы: вызов, на котором она стояла, — по ответу пользователя («Запустить» — исполнить
    /// без нового вопроса; отказ и ответ на вопрос — шаг словами, chat_pending.resume_step), затем оставшиеся вызовы
    /// круга. Инструменты MCP — по серверу и имени (`targets` паузы): каталог продолжения мог пронумеровать иначе,
    /// а доступ, «Интернет» и выключение — убрать инструмент из набора: тогда шаг chat_pending.GONE без вызова.
    /// Картинки payload хранит ссылкой (photo_refs): файлы читаются заново, пропавший — пометкой (fill_photos).
    fn _resume(slf: Py<Self>, py: Python<'_>) -> PyResult<Value> {
        execute(py, chat_resume_tools(slf.into_any()))
    }

    /// Инструменты выбранных MCP (mcp_client.Tools.discover), затем ответ модели. Сервер, что не ответил, —
    /// шаг-ошибка с его именем (событие `tool` с `skipped`: страница перечитает ответ, не крутя плашку); ответ
    /// идёт с остальными инструментами.
    fn _read(slf: Py<Self>, py: Python<'_>) -> PyResult<Value> {
        execute(py, chat_read_answer(slf.into_any()))
    }

    /// Ответ модели до конца; итог — слова ошибки или None. Конец — `[DONE]` или `finish_reason`:
    /// поток, кончившийся без них (обрыв, HTML с кодом 200, пустой ответ), — ошибка, а не готовый
    /// ответ. Предел длины модели допускает ограниченное продолжение. При исчерпании попыток, объёма (ANSWER_MAX)
    /// или срока (STREAM_TOTAL_SEC) прочитанное сохраняется с пометкой. С `tools` — круги: круг принёс
    /// структурные вызовы и кончился любым признаком, кроме `length` и обрыва (None), — студия их исполняет и
    /// зовёт модель снова; текстовый `<tool_call>` разбирается только у локальной модели и не через Cleaner; после
    /// tool_rounds кругов запрос без tools. Срок — один на весь ответ: проверяется и перед каждым кругом и вызовом.
    /// Последний круг кончился вызовами, которые уже не исполнялись, или `finish_reason: tool_calls` без вызовов —
    /// и без текста: ошибка NO_ANSWER, а не пустой ответ.
    fn _read_model(slf: Py<Self>, py: Python<'_>) -> PyResult<Value> {
        execute(py, chat_model_stream(py, slf.into_any())?)
    }

    /// Ход со сканом: ждать документы раз в SCAN_POLL_SEC (событие `ocr` — при смене страниц без слоя),
    /// затем — пока раннер распознавания освобождает карту (ocr.idle), и только тогда контекст (compose,
    /// фото, дата) и предел модели. Итог — слова ошибки (документ не распознан, не помещается) или None.
    /// Отмена хода (не остановка службы) отменяет ждущие в очереди документы, идущий дорабатывает.
    fn _await_scans(slf: Py<Self>, py: Python<'_>) -> PyResult<Value> {
        execute(py, chat_await_scans(slf.into_any()))
    }

    /// Контекст хода в потоке (`_turn_context`): знания, предел, фото. Итог — слова ошибки (не помещается,
    /// хранилище) или None.
    fn _context(slf: Py<Self>, py: Python<'_>) -> PyResult<Value> {
        execute(py, chat_stream_context(slf.into_any()))
    }

    fn run(slf: Py<Self>, py: Python<'_>) -> PyResult<Value> {
        execute(py, chat_run_stream(slf.into_any()).discard_result())
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.conn)?;
        visit.call(&self.messages)?;
        visit.call(&self.mcp_model_target)?;
        visit.call(&self.mcp_model_tool)?;
        visit.call(&self.answer)?;
        visit.call(&self.queue)?;
        visit.call(&self.task)?;
        visit.call(&self.tools)?;
        visit.call(&self.mcp)?;
        visit.call(&self.mcp_ids)?;
        visit.call(&self.mcp_explicit)?;
        visit.call(&self.mcp_rules)?;
        visit.call(&self.steps)?;
        visit.call(&self._encoded_steps)?;
        visit.call(&self.known)?;
        visit.call(&self.reasoning)?;
        visit.call(&self.scans)?;
        visit.call(&self.cut)?;
        visit.call(&self.knowledge_cache)?;
        visit.call(&self.page_cache)?;
        visit.call(&self.scan_state)?;
        visit.call(&self.cleaner_preview)?;
        visit.call(&self.params)?;
        visit.call(&self.sampling)?;
        visit.call(&self.system)?;
        visit.call(&self.resume)?;
        visit.call(&self.seen)?;
        visit.call(&self.rest)?;
        visit.call(&self.confirmed)?;
        visit.call(&self.confirmed_contract)?;
        visit.call(&self.gone)?;
        visit.call(&self.photos)?;
        visit.call(&self.applied_parameters)?;
        visit.call(&self.usage)?;
        visit.call(&self.reported_tokens)?;
        visit.call(&self.round_images)
    }

    #[getter]
    fn content<'py>(&self, py: Python<'py>) -> PyResult<Obj<'py>> {
        self.answer.bind(py).getattr("text")
    }

    #[setter]
    fn set_content(&mut self, py: Python<'_>, value: &str) -> PyResult<()> {
        self.answer = Py::new(py, TurnText::new(value))?;
        Ok(())
    }

    fn metrics<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        chat_metrics(
            self.applied_parameters.bind(py),
            self.usage.bind(py),
            self.gen_sec,
            self.spent_ms,
            now(py)? - self.began,
        )
    }

    fn _report_tokens<'py>(slf: &Bound<'py, Self>, usage: &Dict<'py>) -> PyResult<()> {
        stream_report(slf.as_any(), usage)
    }

    fn waited(&self, py: Python<'_>) -> PyResult<Option<f64>> {
        self.card_wait
            .map(|(start, _)| now(py).map(|t| t - start))
            .transpose()
    }

    fn _card_gateway(&self, py: Python<'_>) -> PyResult<bool> {
        let conn = self.conn.bind(py);
        Ok(conn.getattr("kind")?.eq("srvllm")? || conn.getattr("s06")?.is_truthy()?)
    }

    fn _card_free(slf: &Bound<'_, Self>) -> PyResult<()> {
        dialog_card_accepted(slf.as_any())
    }

    fn _after_card_wait(&mut self, py: Python<'_>, start: f64) -> PyResult<()> {
        self.deadline += now(py)? - start;
        self.part_deadline += now(py)? - start;
        Ok(())
    }

    fn put(&self, py: Python<'_>, kind: &str, data: &Obj<'_>) -> PyResult<()> {
        if self.listening {
            self.queue
                .bind(py)
                .call_method1("put_nowait", ((kind, data),))?;
        }
        Ok(())
    }

    fn disconnect(&mut self, py: Python<'_>) -> PyResult<()> {
        self.listening = false;
        self.queue = py.import("asyncio")?.call_method0("Queue")?.unbind();
        Ok(())
    }

    fn _save(slf: &Bound<'_, Self>) -> PyResult<()> {
        let py = slf.py();
        dialog_checkpoint(
            &database(py)?,
            slf.as_any(),
            now(py)?,
            py.import("chat_limits")?.getattr("SAVE_SEC")?.extract()?,
        )
    }

    fn _delta<'py>(slf: &Bound<'py, Self>, text: &Bound<'py, PyString>) -> PyResult<()> {
        let py = slf.py();
        stream_delta(
            &database(py)?,
            slf.as_any(),
            text,
            &py.import("clock")?.getattr("NOW")?,
            py.import("chat_limits")?.getattr("SAVE_SEC")?.extract()?,
        )
    }

    fn thought_out<'py>(slf: &Bound<'py, Self>) -> PyResult<(Option<Obj<'py>>, Option<f64>)> {
        turn_thought(slf.as_any(), &slf.py().import("clock")?.getattr("NOW")?)
    }

    fn _think_end(slf: &Bound<'_, Self>) -> PyResult<()> {
        if slf.borrow().think_from.is_some() {
            turn_thought_end(slf.as_any(), &slf.py().import("clock")?.getattr("NOW")?)?;
        }
        Ok(())
    }

    fn _think<'py>(slf: &Bound<'py, Self>, piece: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
        let py = slf.py();
        stream_reasoning(
            slf.as_any(),
            piece,
            now(py)?,
            py.import("chat_limits")?.as_any(),
            &py.import("sections")?.getattr("is_local")?,
        )
    }

    fn _request<'py>(slf: &Bound<'py, Self>, offer: bool) -> PyResult<List<'py>> {
        let py = slf.py();
        turn_request_messages(
            slf.as_any(),
            offer,
            &py.import("web")?.getattr("specs")?,
            py.import("chat_limits")?.as_any(),
            py.import("chat_system")?.getattr("MCP_NOTE")?.extract()?,
        )
    }

    fn _fit<'py>(slf: &Bound<'py, Self>, step: &Dict<'py>) -> PyResult<Dict<'py>> {
        turn_fit_result(slf.as_any(), step, slf.py().import("chat_limits")?.as_any())
    }

    #[pyo3(signature=(budget, *, offer))]
    fn _compact_tool_results(slf: &Bound<'_, Self>, budget: i64, offer: bool) -> PyResult<usize> {
        let py = slf.py();
        let core = py.import("chat_core")?;
        let request = Self::_request(slf, offer)?;
        let task = slf.borrow();
        compact_tools(
            task.messages.bind(py),
            &request,
            task.ratio,
            task.spec_size,
            budget,
            core.getattr("HISTORY_RESULT_CHARS")?.extract()?,
            core.getattr("TOOL_CONTEXT_CUT")?.extract()?,
        )
    }

    fn _short_reasoning<'py>(slf: &Bound<'py, Self>, payload: &Obj<'py>) -> PyResult<Obj<'py>> {
        dialog_short_reasoning(
            slf.as_any(),
            payload,
            &slf.py().import("sections")?.getattr("is_local")?,
        )
    }

    fn _recovery<'py>(slf: &Bound<'py, Self>, stage: &Obj<'py>) -> PyResult<()> {
        dialog_recovery_event(slf.as_any(), stage)
    }

    fn _answer_limit_too_big(&self, py: Python<'_>) -> PyResult<bool> {
        turn_output_full(
            self.params.bind(py),
            &self.limit.into_pyobject(py)?,
            &py.import("chat_limits")?.getattr("RESERVE_TOKENS")?,
        )
    }

    fn _retain_summary<'py>(
        slf: &Bound<'py, Self>,
        summary: Obj<'py>,
        seed: &Obj<'py>,
        turns: &Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        let py = slf.py();
        let handlers = (
            py.import("mcp_sections")?.getattr("chat_text_layout")?,
            py.import("chat_core")?.getattr("_document")?,
            py.import("chat_skills")?.getattr("human")?,
            py.import("chat_handoff")?.getattr("retain")?,
        );
        let tokens = py
            .import("chat_limits")?
            .getattr("SUMMARY_TOKENS")?
            .extract()?;
        stream_retain_summary(
            &database(py)?,
            slf.as_any(),
            summary,
            seed,
            turns,
            tokens,
            handlers,
        )
    }

    fn _summary_request<'py>(
        slf: &Bound<'py, Self>,
        item: (&str, &str, &str),
    ) -> PyResult<Obj<'py>> {
        let py = slf.py();
        let task = slf.borrow();
        let conn = task.conn.bind(py);
        let openai = !conn.is_none()
            && py
                .import("capabilities")?
                .call_method1("profile", (conn,))?
                .eq("openai")?;
        let thinking = task.mcp_model_sid.is_some()
            && py
                .import("mcp_sections")?
                .call_method1("chat_controls", (&task.mcp_model_tool,))?
                .get_item("thinking_ok")?
                .is_truthy()?;
        let model = py
            .import("model_options")?
            .call_method1("api_id", (conn, "chat", &task.model))?;
        let payload = summary_request(
            item.0,
            item.1,
            item.2,
            &model,
            openai,
            thinking,
            py.import("chat_limits")?.as_any(),
        )?;
        Self::_short_reasoning(slf, payload.as_any())
    }

    fn _continue<'py>(slf: &Bound<'py, Self>, partial: &Obj<'py>) -> PyResult<()> {
        let py = slf.py();
        if slf.borrow().recovery.as_deref() == Some("continue") && !partial.is_truthy()? {
            return Ok(());
        }
        continue_request(
            slf.borrow().messages.bind(py),
            partial,
            &py.import("chat_limits")?.getattr("CONTINUE_NOTE")?,
        )?;
        Self::_recovery(slf, PyString::new(py, "continue").as_any())
    }

    fn _held<'py>(&self, py: Python<'py>) -> PyResult<List<'py>> {
        let mcp = self.mcp.bind(py);
        let open = if mcp.is_truthy()? {
            mcp.getattr("open_world")?
        } else {
            PyTuple::empty(py).into_any()
        };
        held_tools(
            py.import("web")?.getattr("NAMES")?.cast()?,
            self.tools.bind(py),
            &open,
        )
    }

    fn _cleaner_request<'py>(slf: &Bound<'py, Self>, response: &Obj<'py>) -> PyResult<()> {
        let py = slf.py();
        let route = py.import("cleaner_route")?;
        let found = response
            .getattr("headers")?
            .call_method1("get", (route.getattr("REQUEST_HEADER")?, ""))?;
        dialog_store_request(
            &database(py)?,
            slf.as_any(),
            &found,
            &route.getattr("request_value")?,
        )
    }

    fn _cut_time<'py>(&self, py: Python<'py>) -> PyResult<Obj<'py>> {
        let limits = py.import("chat_limits")?;
        let marker = limits.getattr(if self.long {
            "CUT_TIME_PARTS"
        } else {
            "CUT_TIME"
        })?;
        self.answer
            .bind(py)
            .try_borrow_mut()?
            .append(marker.extract()?);
        limits.getattr("TIME_WORDS")
    }

    fn _web_on(&self, py: Python<'_>) -> PyResult<bool> {
        dialog_can_search(
            &database(py)?,
            &self.chat_id.as_str().into_pyobject(py)?.into_any(),
            self.conn.bind(py),
            &py.import("cleaner_route")?.getattr("web_allowed")?,
        )
    }

    fn _protect(slf: &Bound<'_, Self>) -> PyResult<()> {
        let py = slf.py();
        dialog_protect(&database(py)?, &slf.getattr("chat_id")?, slf.as_any())?;
        log(
            slf.as_any(),
            py.import("chat_limits")?.as_any(),
            "чат %s: ответ %s — защищённый источник, «Интернет» выключен",
            None,
        )
    }

    fn _polls(&self, py: Python<'_>, c: &Obj<'_>) -> PyResult<bool> {
        dialog_tool_polls(self.mcp.bind(py), c)
    }

    fn _seen_key(&self, py: Python<'_>, c: &Obj<'_>) -> PyResult<String> {
        let raw = c.getattr("arguments")?;
        let raw = if raw.is_truthy()? {
            raw
        } else {
            PyString::new(py, "{}").into_any()
        };
        let args = py.import("web")?.call_method1("args_of", (raw,))?;
        let mcp = self.mcp.bind(py);
        let calls = if mcp.is_truthy()? {
            mcp.getattr("calls")?.cast_into()?
        } else {
            PyDict::new(py)
        };
        stream_call_key(c, &calls, &args)
    }

    fn _step<'py>(slf: &Bound<'py, Self>, step: &Dict<'py>) -> PyResult<()> {
        let py = slf.py();
        let outcome = stream_step(&database(py)?, slf.as_any(), step)?;
        let task = slf.borrow();
        py.import("chat_limits")?.getattr("log")?.call_method1(
            "info",
            (
                "чат %s: ответ %s — шаг %s: %s",
                task.chat_id.chars().take(8).collect::<String>(),
                task.message_id.chars().take(8).collect::<String>(),
                step.as_any().get_item("kind")?,
                outcome,
            ),
        )?;
        Ok(())
    }

    fn _fallback_calls<'py>(
        slf: &Bound<'py, Self>,
        text: &Bound<'py, PyString>,
        ending: &Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        let py = slf.py();
        if !round_text_calls(
            slf.as_any(),
            text.to_str()?,
            ending,
            &py.import("sections")?.getattr("is_local")?,
        )? {
            return Ok((text, PyList::empty(py)).into_pyobject(py)?.into_any());
        }
        py.import("chat_context")?
            .call_method1("_text_calls", (text,))
    }
}
