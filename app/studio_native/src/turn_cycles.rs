//! Переходы между кругами ответа, разбор отказа шлюза и пересказ по частям.
use crate::async_task::Task;
use crate::conversation::summary_candidate;
use crate::streaming::{round_payload, tool_refusal};
use crate::turn::spec_tokens;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(crate) fn round_history(task: &Value<'_>) -> PyResult<()> {
    let resume = task.getattr("resume")?;
    if resume.is_none() {
        let n = crate::context::history_end(task.getattr("messages")?.cast()?)?;
        return task.setattr("history_end", n);
    }
    // У старых пауз нет границы. Сжатие в этом случае недопустимо.
    task.setattr(
        "history_end",
        resume.call_method1("get", ("history_end", 0))?,
    )?;
    for key in ["compacted", "forced"] {
        task.setattr(key, resume.call_method1("get", (key, false))?)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn round_free_images(task: &Value<'_>, local: &Value<'_>) -> PyResult<bool> {
    let conn = task.getattr("conn")?;
    let release = !conn.is_none()
        && !task.getattr("freed")?.is_truthy()?
        && conn.getattr("kind")?.eq("srvllm")?
        && local.call1((conn, task.getattr("model")?))?.is_truthy()?;
    if release {
        task.setattr("freed", true)?;
    }
    Ok(release)
}

#[pyfunction]
pub(super) fn round_request<'py>(
    task: &Value<'py>,
    specs: &List<'py>,
    model: &Value<'py>,
    local: &Value<'py>,
    retry: bool,
    mcp_output: Option<i64>,
) -> PyResult<Option<Dict<'py>>> {
    let mcp = match mcp_output {
        Some(output)
            if !task.getattr("mcp_model_sid")?.is_none() && !task.getattr("limit")?.is_none() =>
        {
            Some((
                task.getattr("limit")?.extract()?,
                task.getattr("spec_size")?.extract()?,
                task.getattr("ratio")?.extract()?,
                output,
            ))
        }
        _ => None,
    };
    let conn = task.getattr("conn")?;
    let thinking = if !conn.is_none()
        && !task.getattr("thinking")?.is_none()
        && local.call1((conn, task.getattr("model")?))?.is_truthy()?
    {
        Some(!retry && task.getattr("thinking")?.is_truthy()?)
    } else {
        None
    };
    round_payload(
        task.getattr("params")?.cast()?,
        model,
        &task.call_method1("_request", (!specs.is_empty(),))?,
        specs,
        thinking,
        mcp,
    )
}

#[pyclass(module = "studio_native._core")]
pub(super) struct TurnRounds {
    maximum: usize,
    retried: bool,
    #[pyo3(get)]
    pub(super) retries: usize,
}

type Decision<'py> = (&'static str, Option<Value<'py>>, bool);

#[pymethods]
impl TurnRounds {
    #[new]
    pub(super) fn new(maximum: usize) -> Self {
        Self {
            maximum,
            retried: false,
            retries: 0,
        }
    }

    fn offer<'py>(
        &self,
        task: &Value<'py>,
        extra: &List<'py>,
        builtin: &List<'py>,
    ) -> PyResult<(List<'py>, bool, bool)> {
        let count = task.getattr("rounds")?.extract::<usize>()?;
        let specs = if count < self.maximum {
            extra.as_any().add(builtin)?.cast_into::<PyList>()?
        } else {
            PyList::empty(task.py())
        };
        task.setattr(
            "spec_size",
            spec_tokens(&specs, task.getattr("ratio")?.extract()?)?,
        )?;
        let first = !specs.is_empty() && count == 0 && task.getattr("resume")?.is_none();
        Ok((specs, first, first && extra.is_empty()))
    }

    pub(super) fn accept<'py>(
        &mut self,
        task: &Value<'py>,
        ending: &Value<'py>,
        limits: &Value<'py>,
        local: &Value<'py>,
    ) -> PyResult<Decision<'py>> {
        if ending.is(&limits.getattr("TOOLS_REFUSED")?) {
            task.setattr("builtin_off", true)?;
            self.retried = true;
            return Ok(("retry", None, false));
        }
        if ending.is(&limits.getattr("TOO_LONG")?) {
            if task.call_method0("_answer_limit_too_big")?.is_truthy()? {
                return Ok(("stop", Some(limits.getattr("PARAM_TOO_BIG")?), false));
            }
            if task.getattr("forced")?.is_truthy()? || task.getattr("limit")?.is_none() {
                return Ok(("stop", Some(limits.getattr("TOO_LONG_WORDS")?), false));
            }
            task.setattr("forced", true)?;
            return Ok(("compact", None, false));
        }
        if ending.eq(limits.getattr("BUSY")?)? {
            let action = if round_free_images(task, local)? {
                "release"
            } else {
                "wait"
            };
            return Ok((action, None, false));
        }
        // Запоминаем отказ инструментов только после успешного повтора.
        let cache = self.retried && !task.getattr("conn")?.is_none();
        self.retried = false;
        if ending.eq("length")?
            && self.retries < limits.getattr("LENGTH_RETRIES")?.extract::<usize>()?
        {
            self.retries += 1;
            return Ok(("continue", None, cache));
        }
        Ok(("ready", None, cache))
    }
}

#[pyfunction]
pub(super) fn round_tools(
    task: &Value<'_>,
    offer: bool,
    calls: &List<'_>,
    ending: &Value<'_>,
) -> PyResult<Option<usize>> {
    if !offer || calls.is_empty() || ending.is_none() || ending.eq("length")? {
        return Ok(None);
    }
    task.setattr("rounds", task.getattr("rounds")?.add(1)?)?;
    task.setattr("part_round", false)?;
    task.getattr("parts")?.extract()
}

#[pyfunction]
pub(super) fn round_count(task: &Value<'_>, calls: &List<'_>, before: usize) -> PyResult<()> {
    if task.getattr("parts")?.gt(before)? {
        for call in calls {
            if !call.getattr("name")?.eq("run_part")? {
                return Ok(());
            }
        }
        task.setattr("rounds", task.getattr("rounds")?.sub(1)?)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn usage_payload<'py>(
    payload: &Dict<'py>,
    cache: &Dict<'py>,
    ident: &Value<'py>,
    recipient: &Value<'py>,
) -> PyResult<(bool, Dict<'py>)> {
    if cache.call_method1("get", (ident,))?.eq(recipient)? {
        return Ok((false, payload.clone()));
    }
    let out = payload.copy()?;
    out.set_item("stream_options", obj!(payload.py(),"include_usage"=>true))?;
    Ok((true, out))
}

#[pyfunction]
pub(super) fn refused_usage(
    cache: &Dict<'_>,
    ident: &Value<'_>,
    recipient: &Value<'_>,
    maximum: usize,
) -> PyResult<()> {
    if !cache.contains(ident)? && cache.len() >= maximum {
        if let Some((old, _)) = cache.iter().next() {
            cache.del_item(old)?;
        }
    }
    cache.set_item(ident, recipient)
}

type Refusal<'py> = (Option<&'static str>, Option<Value<'py>>, Option<Value<'py>>);

#[pyfunction]
pub(super) fn round_refusal<'py>(
    task: &Value<'py>,
    text: &str,
    offer: bool,
    builtin_only: bool,
    profiles: &Value<'py>,
    limits: &Value<'py>,
) -> PyResult<Refusal<'py>> {
    if crate::dialog_stream_flow::context_refusal(text) {
        return Ok((Some("length"), None, Some(limits.getattr("TOO_LONG")?)));
    }
    let params = task.getattr("params")?;
    let efforts = profiles.getattr("EFFORT_PARAMS")?;
    let effort = PyDict::new(task.py());
    for (key, value) in params.cast::<PyDict>()? {
        if efforts.contains(&key)? {
            effort.set_item(key, value)?;
        }
    }
    let refusal = profiles.getattr("refusal")?;
    let words = refusal.call1((text, effort))?;
    if !words.is_none() {
        return Ok((Some("effort"), Some(words), None));
    }
    let sampling = task.getattr("sampling")?;
    let kwargs = obj!(task.py(),"sampling"=>&sampling);
    let words = refusal.call((text, sampling), Some(&kwargs))?;
    if !words.is_none() {
        return Ok((Some("sampling"), Some(words), None));
    }
    if offer {
        match tool_refusal(text, builtin_only, profiles.getattr("REJECTED")?.extract()?) {
            Some("builtin") => {
                return Ok((
                    Some("builtin"),
                    None,
                    Some(limits.getattr("TOOLS_REFUSED")?),
                ));
            }
            Some(_) => {
                let mcp = task.getattr("mcp")?;
                let key = if mcp.is_truthy()? && mcp.getattr("specs")?.is_truthy()? {
                    "NO_MCP"
                } else {
                    "NO_WEB_TOOLS"
                };
                return Ok((Some("unsupported"), Some(limits.getattr(key)?), None));
            }
            None => (),
        }
    }
    let words = refusal.call1((text, params))?;
    if words.is_none() {
        Ok((None, None, None))
    } else {
        Ok((Some("profile"), Some(words), None))
    }
}

#[pyfunction]
pub(super) fn round_text_calls(
    task: &Value<'_>,
    text: &str,
    ending: &Value<'_>,
    local: &Value<'_>,
) -> PyResult<bool> {
    if ending.is_none() || ending.eq("length")? || !text.contains("<tool_call>") {
        return Ok(false);
    }
    let conn = task.getattr("conn")?;
    Ok(!conn.is_none()
        && local.call1((&conn, task.getattr("model")?))?.is_truthy()?
        && !conn.getattr("cleaner")?.is_truthy()?
        && !conn.getattr("routed")?.is_truthy()?)
}

#[pyclass(module = "studio_native._core")]
struct SummaryBatches {
    transcript: String,
    batch: usize,
    #[pyo3(get)]
    summary: String,
    limit: usize,
    offset: usize,
    end: usize,
    repair: bool,
    retried: bool,
}

impl SummaryBatches {
    fn advance(&mut self) {
        self.offset = self.end;
        let rest = &self.transcript[self.offset..];
        self.end = rest
            .char_indices()
            .nth(self.batch)
            .map_or(self.transcript.len(), |(n, _)| self.offset + n);
    }
}

type BatchResult<'py> = Option<(Option<String>, Option<Value<'py>>)>;

#[pymethods]
impl SummaryBatches {
    #[new]
    fn new(transcript: String, batch: usize, seed: String, limit: usize) -> PyResult<Self> {
        if batch == 0 {
            return Err(PyValueError::new_err("batch"));
        }
        let mut plan = Self {
            transcript,
            batch,
            summary: seed,
            limit,
            offset: 0,
            end: 0,
            repair: false,
            retried: false,
        };
        plan.advance();
        Ok(plan)
    }

    fn next<'py>(&self, limits: &Value<'py>) -> PyResult<Option<(String, String, Value<'py>)>> {
        if self.offset == self.end {
            return Ok(None);
        }
        let footer = limits.getattr(if self.repair {
            "SUMMARY_REPAIR"
        } else {
            "SUMMARY_END"
        })?;
        Ok(Some((
            self.summary.clone(),
            self.transcript[self.offset..self.end].to_owned(),
            footer,
        )))
    }

    fn accept<'py>(
        &mut self,
        error: &Value<'py>,
        ending: &Value<'py>,
        text: &str,
        limits: &Value<'py>,
    ) -> PyResult<BatchResult<'py>> {
        if ending.is(&limits.getattr("BUSY")?) {
            return Ok(Some((None, Some(limits.getattr("SUMMARY_BUSY")?))));
        }
        let chunk = &self.transcript[self.offset..self.end];
        let candidate = summary_candidate(text, &self.summary, chunk, self.limit);
        if error.is_truthy()?
            || !(ending.eq("stop")? || ending.eq("length")?)
            || candidate.is_none()
        {
            return Ok(Some((None, Some(error.clone()))));
        }
        if let Some(value) = candidate.filter(|v| !v.is_empty()) {
            self.summary = value;
            self.advance();
            self.repair = false;
        } else if self.retried {
            return Ok(Some((None, Some(limits.getattr("SUMMARY_FAILED")?))));
        } else {
            self.retried = true;
            self.repair = true;
        }
        Ok(None)
    }
}

#[pyfunction]
pub(crate) fn chat_summary_batches(
    task: Py<PyAny>,
    transcript: String,
    batch: usize,
    seed: String,
) -> Task {
    Task::new(move |io| async move {
        let mut batches = Python::attach(|py| {
            task.call_method1(py, "_recovery", ("summary",))?;
            let tokens = py
                .import("chat_limits")?
                .getattr("SUMMARY_TOKENS")?
                .extract::<f64>()?;
            let ratio = task.getattr(py, "ratio")?.extract::<f64>(py)?;
            SummaryBatches::new(transcript, batch, seed, (tokens * ratio) as usize)
        })?;
        while batches.offset != batches.end {
            let response = io
                .wait(|py| {
                    let limits = py.import("chat_limits")?;
                    let item = batches.next(&limits)?;
                    let payload = task.call_method1(py, "_summary_request", (item,))?;
                    task.bind(py).call_method(
                        "_round",
                        (payload, false),
                        Some(&obj!(py, "silent"=>true)),
                    )
                })
                .await?;
            let failure = Python::attach(|py| {
                let result = response.bind(py);
                batches
                    .accept(
                        &result.get_item(0)?,
                        &result.get_item(1)?,
                        result.get_item(3)?.extract()?,
                        py.import("chat_limits")?.as_any(),
                    )?
                    .map(|pair| pair.into_py_any(py))
                    .transpose()
            })?;
            if let Some(failure) = failure {
                return Ok(failure);
            }
        }
        Python::attach(|py| (batches.summary, py.None()).into_py_any(py))
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_summary_batches, m)?)?;
    m.add_class::<TurnRounds>()?;
    m.add_class::<SummaryBatches>()?;
    m.add_function(wrap_pyfunction!(round_history, m)?)?;
    m.add_function(wrap_pyfunction!(round_free_images, m)?)?;
    m.add_function(wrap_pyfunction!(round_request, m)?)?;
    m.add_function(wrap_pyfunction!(round_tools, m)?)?;
    m.add_function(wrap_pyfunction!(round_count, m)?)?;
    m.add_function(wrap_pyfunction!(round_text_calls, m)?)?;
    m.add_function(wrap_pyfunction!(usage_payload, m)?)?;
    m.add_function(wrap_pyfunction!(refused_usage, m)?)?;
    m.add_function(wrap_pyfunction!(round_refusal, m)?)?;
    Ok(())
}
