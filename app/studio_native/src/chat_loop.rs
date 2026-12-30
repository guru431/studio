//! Цикл ответа. Каждый переход отдаёт asyncio ровно одну операцию для ожидания.
//! Исключения и отмену обрабатывает владелец задачи, транзакции через await не переходят.
use crate::chat_execution::log;
use crate::dialog_stream_flow::{dialog_stream_offer, dialog_stream_tools};
use crate::sqlite::Obj;
use crate::stream_delivery::stream_start_rounds;
use crate::streaming::no_tools_cache;
use crate::turn_controls::turn_completion;
use crate::turn_cycles::{TurnRounds, round_count, round_request};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

enum Stage {
    Start,
    Resume,
    Compact {
        specs: Py<PyList>,
        first: bool,
        builtin: bool,
    },
    Model(Py<PyList>),
    Release,
    Retry,
    Tools {
        calls: Py<PyList>,
        before: usize,
        separate: bool,
    },
    Done,
}

#[pyclass(module = "studio_native._core")]
pub(super) struct ChatLoop {
    stage: Stage,
    key: Py<PyAny>,
    rounds: Py<TurnRounds>,
    #[pyo3(get)]
    pub(super) error: Option<Py<PyAny>>,
}

#[pymethods]
impl ChatLoop {
    #[new]
    pub(super) fn new(task: &Obj<'_>) -> PyResult<Self> {
        let py = task.py();
        let key = stream_start_rounds(
            task,
            &py.import("clock")?.getattr("NOW")?,
            py.import("chat_limits")?.as_any(),
            &py.import("mcp_sections")?.getattr("chat_controls")?,
        )?;
        let maximum = py
            .import("chat_context")?
            .call_method0("tool_rounds")?
            .extract()?;
        Ok(Self {
            stage: Stage::Start,
            key: key.map_or_else(|| py.None(), Bound::unbind),
            rounds: Py::new(py, TurnRounds::new(maximum))?,
            error: None,
        })
    }

    pub(super) fn advance<'py>(
        &mut self,
        task: &Obj<'py>,
        result: &Obj<'py>,
    ) -> PyResult<Option<Obj<'py>>> {
        let py = task.py();
        let limits = py.import("chat_limits")?;
        let clock = py.import("clock")?;
        let rounds = self.rounds.bind(py);
        match std::mem::replace(&mut self.stage, Stage::Done) {
            Stage::Done => return Ok(None),
            Stage::Start => {
                if !task.getattr("resume")?.is_none() {
                    self.stage = Stage::Resume;
                    return task.call_method0("_resume").map(Some);
                }
            }
            Stage::Resume => {
                if !result.is_none() {
                    return self.tool_error(result, &limits);
                }
                if task
                    .getattr("answer")?
                    .call_method0("needs_space")?
                    .is_truthy()?
                {
                    task.call_method1("_delta", ("\n\n",))?;
                }
            }
            Stage::Retry => {
                if !result.is_none() {
                    self.error = Some(result.clone().unbind());
                    return Ok(None);
                }
            }
            Stage::Release => {}
            Stage::Compact {
                specs,
                first,
                builtin,
            } => {
                if result.is_truthy()? {
                    self.error = Some(result.clone().unbind());
                    return Ok(None);
                }
                let limit = task.getattr("limit")?;
                if !limit.is_none() && task.getattr("rounds")?.is_truthy()? {
                    let budget = limit.sub(limits.getattr("RESERVE_TOKENS")?)?;
                    task.call_method(
                        "_compact_tool_results",
                        (budget,),
                        Some(&obj!(py,
                        "offer"=>!specs.bind(py).is_empty())),
                    )?;
                }
                let model = py.import("model_options")?.call_method1(
                    "api_id",
                    (task.getattr("conn")?, "chat", task.getattr("model")?),
                )?;
                let local = py.import("sections")?.getattr("is_local")?;
                let maximum = py
                    .import("mcp_sections")?
                    .getattr("CHAT_MAX_OUTPUT")?
                    .extract()?;
                let Some(payload) = round_request(
                    task,
                    specs.bind(py),
                    &model,
                    &local,
                    rounds.borrow().retries > 0,
                    maximum,
                )?
                else {
                    self.error = Some(limits.getattr("TOO_LONG_WORDS")?.unbind());
                    return Ok(None);
                };
                self.stage = Stage::Model(specs);
                return task
                    .call_method(
                        "_round",
                        (payload, first),
                        Some(&obj!(py, "builtin_only"=>builtin)),
                    )
                    .map(Some);
            }
            Stage::Model(specs) => {
                let error = result.get_item(0)?;
                if !error.is_none() {
                    self.error = Some(error.unbind());
                    return Ok(None);
                }
                let ending = result.get_item(1)?;
                let text = result.get_item(3)?;
                let local = py.import("sections")?.getattr("is_local")?;
                let (action, words, cache) =
                    rounds.borrow_mut().accept(task, &ending, &limits, &local)?;
                if cache {
                    no_tools_cache(
                        limits.getattr("NO_TOOLS")?.cast()?,
                        self.key.bind(py),
                        clock.call_method0("NOW")?.extract()?,
                        limits.getattr("NO_TOOLS_SEC")?.extract()?,
                        limits.getattr("CONTEXT_KEEP")?.extract()?,
                    )?;
                    log(
                        task,
                        &limits,
                        "чат %s: ответ %s — шлюз не принял встроенные инструменты",
                        None,
                    )?;
                }
                match action {
                    "stop" => {
                        self.error = words.map(Bound::unbind);
                        return Ok(None);
                    }
                    "retry" => {}
                    "compact" => {
                        self.stage = Stage::Retry;
                        return task
                            .call_method("_compact", (specs,), Some(&obj!(py, "force"=>true)))
                            .map(Some);
                    }
                    "release" => {
                        self.stage = Stage::Release;
                        return task.call_method0("_free_images").map(Some);
                    }
                    "wait" => {
                        self.stage = Stage::Retry;
                        return task.call_method0("_wait_card").map(Some);
                    }
                    "continue" => {
                        task.call_method1("_continue", (text,))?;
                    }
                    _ => {
                        let outcome = dialog_stream_tools(
                            task,
                            !specs.bind(py).is_empty(),
                            result.get_item(2)?.cast_into()?,
                            text,
                            &ending,
                        )?;
                        let calls = outcome.get_item(1)?.cast_into::<PyList>()?;
                        let text = outcome.get_item(2)?;
                        let Some(before) = outcome.get_item(3)?.extract::<Option<usize>>()? else {
                            self.error = turn_completion(
                                task,
                                &ending,
                                &calls,
                                text.extract()?,
                                outcome.get_item(0)?.is_truthy()?,
                                &limits,
                            )?
                            .map(Bound::unbind);
                            return Ok(None);
                        };
                        let separate = !text.is_empty()?
                            && !text.get_item(-1)?.call_method0("isspace")?.is_truthy()?;
                        let tools = task.call_method1("_tools", (&calls, text))?;
                        self.stage = Stage::Tools {
                            calls: calls.unbind(),
                            before,
                            separate,
                        };
                        return Ok(Some(tools));
                    }
                }
            }
            Stage::Tools {
                calls,
                before,
                separate,
            } => {
                round_count(task, calls.bind(py), before)?;
                if !result.is_none() {
                    return self.tool_error(result, &limits);
                }
                if separate {
                    task.call_method1("_delta", ("\n\n",))?;
                }
            }
        }
        if clock.call_method0("NOW")?.gt(task.getattr("deadline")?)? {
            self.error = Some(task.call_method0("_cut_time")?.unbind());
            return Ok(None);
        }
        let offer = dialog_stream_offer(
            task,
            rounds.as_any(),
            &py.import("web")?.getattr("specs")?,
            &py.import("chat_tools")?.getattr("specs")?,
        )?;
        let specs = offer.get_item(0)?.cast_into::<PyList>()?;
        let first = offer.get_item(1)?.is_truthy()?;
        let builtin = offer.get_item(2)?.is_truthy()?;
        let compact = task.call_method1("_compact", (&specs,))?;
        self.stage = Stage::Compact {
            specs: specs.unbind(),
            first,
            builtin,
        };
        Ok(Some(compact))
    }
}

impl ChatLoop {
    fn tool_error<'py>(
        &mut self,
        result: &Obj<'py>,
        limits: &Obj<'py>,
    ) -> PyResult<Option<Obj<'py>>> {
        if !result.is(&limits.getattr("PAUSED")?) {
            self.error = Some(result.clone().unbind());
        }
        Ok(None)
    }
}
