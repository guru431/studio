//! План сжатия, выдача инструментов, накопление текста и события одного хода.
use crate::conversation::boundary_for;
use crate::requests::{fit_result, sane_strings, tool_request};
use crate::response::{chat_end, chat_event};
use crate::streaming::compact_budget;
use pyo3::prelude::*;
use pyo3::types::PyString;
use pyo3::types::{PyDict, PyList, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyclass(module = "studio_native._core")]
#[derive(Default)]
pub(super) struct TurnCompaction {
    #[pyo3(get)]
    pub(super) needed: bool,
    #[pyo3(get)]
    pub(super) error: Option<String>,
    request: Option<Py<PyList>>,
    force: bool,
    budget: i64,
    target: i64,
    overhead: usize,
    used: usize,
}

type Summary<'py> = (usize, f64, List<'py>, List<'py>);

#[pymethods]
impl TurnCompaction {
    #[new]
    pub(super) fn new(
        task: &Value<'_>,
        specs: &Value<'_>,
        force: bool,
        limits: &Value<'_>,
        message_limit: &Value<'_>,
    ) -> PyResult<Self> {
        let mut plan = Self::default();
        let limit = task.getattr("limit")?;
        if limit.is_none() || task.getattr("history_end")?.lt(2)? {
            if force {
                plan.error = Some(limits.getattr("TOO_LONG_WORDS")?.extract()?);
            }
            return Ok(plan);
        }
        if task.getattr("compacted")?.is_truthy()? && !force {
            return Ok(plan);
        }
        let request = task
            .call_method1("_request", (specs.is_truthy()?,))?
            .cast_into::<PyList>()?;
        plan.force = force
            || (!task.getattr("mcp_model_sid")?.is_none()
                && message_limit
                    .call1((task.getattr("mcp_model_tool")?,))?
                    .lt(request.len())?);
        (plan.budget, plan.target, plan.overhead, plan.used) = compact_budget(
            &request,
            specs,
            task.getattr("params")?.cast()?,
            task.getattr("ratio")?.extract()?,
            limit.extract()?,
            limits.getattr("RESERVE_TOKENS")?.extract()?,
            limits.getattr("SUMMARY_THRESHOLD")?.extract()?,
        )?;
        plan.needed = plan.force || plan.used as i64 > plan.target;
        plan.request = Some(request.unbind());
        Ok(plan)
    }

    fn select<'py>(
        &mut self,
        task: &Value<'py>,
        ids: &List<'py>,
        limits: &Value<'py>,
        skill_of: &Value<'py>,
    ) -> PyResult<Option<Summary<'py>>> {
        self.select_for(task, ids, limits, |i| skill_of.call1((i,)))
    }
    pub(super) fn failure<'py>(
        &self,
        words: &Value<'py>,
        limit: &Value<'py>,
        too_big: &Value<'py>,
        fallback: &Value<'py>,
    ) -> PyResult<Option<Value<'py>>> {
        if !self.force && self.used as i64 <= self.budget {
            return Ok(None);
        }
        if words.is_truthy()? {
            return Ok(Some(words.clone()));
        }
        if self.force {
            return Ok(Some(fallback.clone()));
        }
        Ok(Some(
            too_big
                .call1((self.used, limit))?
                .getattr("detail")?
                .get_item("message")?,
        ))
    }
}

impl TurnCompaction {
    pub(super) fn select_for<'py>(
        &mut self,
        task: &Value<'py>,
        ids: &List<'py>,
        limits: &Value<'py>,
        skill_of: impl Fn(usize) -> PyResult<Value<'py>>,
    ) -> PyResult<Option<Summary<'py>>> {
        let Some(request) = &self.request else {
            return Ok(None);
        };
        if !self.needed {
            return Ok(None);
        }
        let request = request.bind(task.py());
        let end = task.getattr("history_end")?.extract::<usize>()?;
        // Если история изменилась, границу записывать нельзя.
        if ids.len() != end {
            if self.force {
                self.error = Some(limits.getattr("TOO_LONG_WORDS")?.extract()?);
            }
            return Ok(None);
        }
        let ratio = task.getattr("ratio")?.extract::<f64>()?;
        let boundary = if self.force {
            end
        } else {
            let overhead = self.overhead + limits.getattr("SUMMARY_TOKENS")?.extract::<usize>()?;
            let Some(boundary) =
                boundary_for(request, end, ratio, self.target, overhead, skill_of)?
            else {
                return Ok(None);
            };
            boundary
        };
        let rate = if self.force && task.getattr("compacted")?.is_truthy()? {
            ratio.min(limits.getattr("RATIO_RANGE")?.get_item(0)?.extract()?)
        } else {
            ratio
        };
        task.setattr("compacted", true)?;
        Ok(Some((
            boundary,
            rate,
            request.get_slice(1, boundary),
            ids.get_slice(0, boundary.saturating_sub(1)),
        )))
    }
}

#[pyfunction]
pub(super) fn turn_request_messages<'py>(
    task: &Value<'py>,
    offer: bool,
    specs: &Value<'py>,
    limits: &Value<'py>,
    mcp_note: &str,
) -> PyResult<List<'py>> {
    let py = task.py();
    let mut note = String::new();
    if offer && task.getattr("tools")?.is_truthy()? {
        let mut names = Vec::new();
        for spec in specs.call1((task.getattr("tools")?,))?.try_iter()? {
            names.push(
                spec?
                    .get_item("function")?
                    .get_item("name")?
                    .extract::<String>()?,
            );
        }
        let kwargs = obj!(py,"tools"=>names.join(", "));
        note = limits
            .getattr("WEB_NOTE")?
            .call_method("format", (), Some(&kwargs))?
            .extract()?;
    }
    let use_mcp = offer
        && task.getattr("mcp")?.is_truthy()?
        && task.getattr("mcp")?.getattr("specs")?.is_truthy()?;
    tool_request(
        task.getattr("messages")?.cast()?,
        &note,
        use_mcp,
        limits.getattr("WEB_UNAVAILABLE_NOTE")?.extract()?,
        mcp_note,
        task.getattr("mcp_rules")?.extract()?,
    )
}

#[pyfunction]
pub(super) fn turn_fit_result<'py>(
    task: &Value<'py>,
    step: &Dict<'py>,
    limits: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let limit = task.getattr("limit")?;
    if limit.is_none() || step.contains("error")? {
        return Ok(step.clone());
    }
    let budget = limit.extract::<i64>()? - limits.getattr("RESERVE_TOKENS")?.extract::<i64>()?;
    let ratio = task.getattr("ratio")?.extract::<f64>()?;
    let cost = (step.as_any().get_item("text")?.len()? as f64 / ratio).ceil() as i64;
    let kwargs = obj!(task.py(),"offer"=>true);
    let used = task
        .call_method(
            "_compact_tool_results",
            (budget.saturating_sub(cost),),
            Some(&kwargs),
        )?
        .extract()?;
    fit_result(
        step,
        budget,
        used,
        cost,
        ratio,
        limits.getattr("CUT_CONTEXT")?.extract()?,
        limits.getattr("NO_ROOM")?.extract()?,
    )
}

#[pyfunction]
pub(crate) fn turn_retain_queries<'py>(
    chat: &Value<'py>,
    uid: &Value<'py>,
) -> PyResult<Value<'py>> {
    let files = (
        "SELECT a.name, a.text FROM attachments a JOIN messages m ON m.id=a.message_id \
         WHERE m.chat_id=? AND a.user_id=? AND m.role='user' AND m.unchosen=0 AND m.status IN ('done','stopped') \
         AND a.kind='document' AND a.source_transcript_id IS NULL AND a.cleaner_used=0 \
         AND a.chars BETWEEN 1 AND 1024 AND length(a.text) BETWEEN 1 AND 1024",
        (chat, uid),
    );
    let first = (
        "SELECT content, skill FROM messages WHERE chat_id=? AND role='user' AND unchosen=0 \
         AND status IN ('done','stopped') ORDER BY created, rowid LIMIT 1",
        (chat,),
    );
    Ok((files, first).into_pyobject(chat.py())?.into_any())
}

type Action<'py> = (Option<Dict<'py>>, Option<Dict<'py>>);
type Confirmation<'py> = (
    Option<Dict<'py>>,
    Option<Dict<'py>>,
    Option<(Value<'py>, Value<'py>)>,
);

#[pyfunction]
pub(super) fn turn_web_action<'py>(
    task: &Value<'py>,
    call: &Value<'py>,
    kind: &Value<'py>,
    n: usize,
    web: &Value<'py>,
    limits: &Value<'py>,
) -> PyResult<Action<'py>> {
    let py = task.py();
    let blocked = if limits.getattr("CALLS_PER_ROUND")?.le(n)? {
        Some("TOO_MANY")
    } else if kind.eq("unknown")? {
        return Ok((
            None,
            Some(obj!(py,"kind"=>kind,"error"=>web.getattr("NOT_OFFERED")?)),
        ));
    } else if !task.getattr("tools")?.is_truthy()? || !task.call_method0("_web_on")?.is_truthy()? {
        task.setattr("tools", PyList::empty(py))?;
        Some("WEB_OFF")
    } else {
        None
    };
    let raw = call.getattr("arguments")?;
    if let Some(reason) = blocked {
        let step = obj!(py,"kind"=>kind);
        step.update(
            web.call_method1("asked", (kind, raw))?
                .cast::<PyDict>()?
                .as_mapping(),
        )?;
        step.set_item("error", limits.getattr(reason)?)?;
        return Ok((None, Some(step)));
    }
    let args = web.call_method1("args_of", (raw,))?;
    let args = if args.is_truthy()? {
        args
    } else {
        PyDict::new(py).into_any()
    };
    let label = web.call_method1("label", (kind, args))?;
    Ok((Some(obj!(py,"kind"=>kind,"label"=>label)), None))
}

#[pyfunction]
pub(super) fn turn_mcp_action<'py>(
    task: &Value<'py>,
    call: &Value<'py>,
    n: usize,
    hint: &Value<'py>,
    needed: &Value<'py>,
    args_of: &Value<'py>,
    limits: &Value<'py>,
) -> PyResult<Confirmation<'py>> {
    let py = task.py();
    let spec = task
        .getattr("mcp")?
        .getattr("calls")?
        .get_item(call.getattr("name")?)?;
    let tool = spec.get_item(1)?;
    let server = spec.get_item(2)?;
    let overflow = limits.getattr("CALLS_PER_ROUND")?.le(n)?;
    if !overflow
        && !call.is(&task.getattr("confirmed")?)
        && needed
            .call1((hint, args_of.call1((call.getattr("arguments")?,))?))?
            .is_truthy()?
    {
        return Ok((None, None, Some((server, tool))));
    }
    let event = obj!(py,"kind"=>"mcp","label"=>format!("{server} · {tool}"));
    let step = if overflow {
        Some(
            obj!(py,"kind"=>"mcp","server"=>server,"tool"=>tool,"error"=>limits.getattr("TOO_MANY")?),
        )
    } else {
        None
    };
    Ok((Some(event), step, None))
}

#[pyfunction]
pub(super) fn turn_builtin_action<'py>(
    name: &Value<'py>,
    kind: &Value<'py>,
    n: usize,
    limits: &Value<'py>,
) -> PyResult<Action<'py>> {
    let event = obj!(name.py(),"kind"=>kind,"label"=>name);
    let step = if limits.getattr("CALLS_PER_ROUND")?.le(n)? {
        Some(obj!(name.py(),"kind"=>kind,"error"=>limits.getattr("TOO_MANY")?))
    } else {
        None
    };
    Ok((Some(event), step))
}

#[pyfunction]
pub(super) fn turn_tool_response(
    task: &Value<'_>,
    call: &Value<'_>,
    step: &Value<'_>,
    for_model: &Value<'_>,
) -> PyResult<()> {
    let msg = obj!(task.py(),"role"=>"tool","tool_call_id"=>call.getattr("id")?,"content"=>for_model.call1((step,))?);
    task.getattr("messages")?.cast::<PyList>()?.append(msg)
}

type CleanerPiece<'py> = (Option<Value<'py>>, Option<Value<'py>>);

#[pyfunction]
pub(crate) fn turn_cleaner_piece<'py>(
    task: &Value<'py>,
    kind: &str,
    data: &Dict<'py>,
    limits: &Value<'py>,
) -> PyResult<CleanerPiece<'py>> {
    let py = task.py();
    let data = sane_strings(data)?;
    let maximum = limits.getattr("ANSWER_MAX")?;
    if let Some(text) = data
        .get_item("text")?
        .filter(|t| t.is_instance_of::<PyString>())
    {
        task.setattr("content", text)?;
        if task
            .getattr("answer")?
            .call_method1("clip", (&maximum, limits.getattr("CUT_SIZE")?))?
            .is_truthy()?
        {
            return Ok((
                None,
                Some(PyString::new(py, "Ответ слишком длинный").into_any()),
            ));
        }
        task.setattr("fresh", true)?;
        task.call_method1(
            "put",
            ("replace", obj!(py,"text"=>task.getattr("content")?)),
        )?;
        task.call_method0("_save")?;
    }
    if kind != "done" {
        return Ok((None, None));
    }
    let raw = if let Some(value) = data
        .get_item("raw")?
        .filter(|t| t.is_instance_of::<PyString>())
    {
        maximum.ge(value.len()?)?.then_some(value)
    } else {
        None
    };
    if data.call_method1("get", ("status",))?.eq("done")? {
        return Ok((raw, None));
    }
    let error = data.call_method1("get", ("error",))?;
    Ok((
        raw,
        Some(if error.is_truthy()? {
            error
        } else {
            PyString::new(py, "Ответ Cleaner оборвался").into_any()
        }),
    ))
}

#[pyfunction]
pub(super) fn turn_completion<'py>(
    task: &Value<'py>,
    ending: &Value<'py>,
    calls: &Value<'py>,
    text: &str,
    continuing: bool,
    limits: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let reason = chat_end(
        ending,
        calls.is_truthy()?,
        text,
        &task.getattr("content")?,
        !task.getattr("mcp_model_sid")?.is_none(),
        continuing,
    )?;
    Ok(match reason {
        Some("empty") => Some(limits.getattr("NO_ANSWER")?),
        Some("lost") => Some(limits.getattr("CUT_OFF")?),
        Some("length") => {
            task.getattr("answer")?
                .call_method1("append", (limits.getattr("CUT_LENGTH")?,))?;
            Some(limits.getattr("CUT_LENGTH_REASON")?)
        }
        _ => None,
    })
}

#[pyfunction]
pub(super) fn turn_scan_query<'py>(scans: &List<'py>) -> (String, Bound<'py, PyTuple>) {
    let marks = vec!["?"; scans.len()].join(", ");
    (
        format!("SELECT state, detail FROM scans WHERE id IN ({marks})"),
        scans.to_tuple(),
    )
}

#[pyfunction]
pub(crate) fn turn_scan_progress<'py>(
    task: &Value<'py>,
    progress: (Value<'py>, Value<'py>),
    rows: &List<'py>,
    mut deadline: f64,
    idle: &Value<'py>,
    now: &Value<'py>,
    timeout: f64,
) -> PyResult<(f64, bool)> {
    let current = obj!(task.py(),"page"=>progress.0,"pages"=>progress.1);
    if !task.getattr("scan_state")?.eq(&current)? {
        deadline = now.call0()?.extract::<f64>()? + timeout;
        task.setattr("scan_state", &current)?;
        task.setattr("fresh", true)?;
        task.call_method1("put", ("ocr", current))?;
    }
    for row in rows {
        if !row.get_item("state")?.eq("done")? {
            return Ok((deadline, false));
        }
    }
    Ok((
        deadline,
        idle.call1((task.getattr("user_id")?,))?.is_truthy()?,
    ))
}

#[pyfunction]
pub(crate) fn turn_checkpoint<'py>(
    task: &Value<'py>,
    now: f64,
    every: f64,
) -> PyResult<Option<Value<'py>>> {
    if now - task.getattr("saved")?.extract::<f64>()? < every {
        return Ok(None);
    }
    task.setattr("saved", now)?;
    let content = task.getattr("content")?;
    let thought = task.call_method0("thought_out")?;
    let args = (
        content,
        thought.get_item(0)?,
        thought.get_item(1)?,
        task.getattr("message_id")?,
    );
    Ok(Some(("UPDATE messages SET content = ?, reasoning = ?, reasoning_sec = ? WHERE id = ? AND status = 'streaming'",args)
        .into_pyobject(task.py())?.into_any()))
}

#[pyclass(module = "studio_native._core")]
pub(super) struct ChatFeed {
    checked: f64,
    interval: f64,
}

#[pymethods]
impl ChatFeed {
    #[new]
    pub(super) fn new(checked: f64, interval: f64) -> Self {
        Self { checked, interval }
    }

    pub(super) fn accept(
        &mut self,
        kind: &str,
        data: &Value<'_>,
        now: f64,
        digest: &Value<'_>,
        active: &Value<'_>,
    ) -> PyResult<Option<(String, bool)>> {
        if !digest.is_none()
            && !matches!(kind, "done" | "error")
            && (kind == "ping" || now - self.checked >= self.interval)
        {
            self.checked = now;
            if !active.call1((digest,))?.is_truthy()? {
                return Ok(None);
            }
        }
        chat_event(kind, data).map(Some)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<TurnCompaction>()?;
    m.add_class::<ChatFeed>()?;
    m.add_function(wrap_pyfunction!(turn_request_messages, m)?)?;
    m.add_function(wrap_pyfunction!(turn_fit_result, m)?)?;
    m.add_function(wrap_pyfunction!(turn_retain_queries, m)?)?;
    m.add_function(wrap_pyfunction!(turn_web_action, m)?)?;
    m.add_function(wrap_pyfunction!(turn_mcp_action, m)?)?;
    m.add_function(wrap_pyfunction!(turn_builtin_action, m)?)?;
    m.add_function(wrap_pyfunction!(turn_tool_response, m)?)?;
    m.add_function(wrap_pyfunction!(turn_cleaner_piece, m)?)?;
    m.add_function(wrap_pyfunction!(turn_completion, m)?)?;
    m.add_function(wrap_pyfunction!(turn_scan_query, m)?)?;
    m.add_function(wrap_pyfunction!(turn_scan_progress, m)?)?;
    m.add_function(wrap_pyfunction!(turn_checkpoint, m)?)?;
    Ok(())
}
