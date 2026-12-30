//! Окно, параметры и выдача запросов моста, повторные квитанции и досланные завершения.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Tuple<'py> = Bound<'py, PyTuple>;
use crate::agent_dispatch::{bridge_arguments, bridge_visible, bridge_window};
use crate::channel::completion_notice;
use pyo3::exceptions::PyAttributeError;

fn accepted<'py>(error: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    if error.is_none() {
        return Ok(None);
    }
    match error.getattr("accepted") {
        Ok(value) => Ok((!value.is_none()).then_some(value)),
        Err(e) if e.is_instance_of::<PyAttributeError>(error.py()) => Ok(None),
        Err(e) => Err(e),
    }
}

fn rejected(task: &Value<'_>) -> PyResult<bool> {
    if task.call_method0("cancelled")?.is_truthy()? {
        return Ok(true);
    }
    let error = task.call_method0("exception")?;
    Ok(!error.is_none() && accepted(&error)?.is_none())
}

fn release(records: &Dict<'_>, key: &Value<'_>, held: &Value<'_>) -> PyResult<()> {
    if records.get_item(key)?.is_some_and(|entry| entry.is(held)) {
        records.del_item(key)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn receipt_finished(
    records: &Dict<'_>,
    key: &Value<'_>,
    held: &Value<'_>,
    task: &Value<'_>,
) -> PyResult<()> {
    if rejected(task)? {
        release(records, key, held)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn receipt_retry<'py>(
    records: &Dict<'py>,
    key: &Value<'py>,
    held: &Value<'py>,
    error: &Value<'py>,
) -> PyResult<Option<Tuple<'py>>> {
    if let Some(reply) = accepted(error)? {
        return Ok(Some((held.getattr("op")?, reply).into_pyobject(held.py())?));
    }
    release(records, key, held)?;
    Ok(None)
}

#[pyfunction]
pub(super) fn receipt_rollback<'py>(
    records: &Dict<'py>,
    key: &Value<'py>,
    error: &Value<'py>,
    undo: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if let Some(held) = records
        .get_item(key)?
        .filter(|v| !key.is_none() && !v.is_none())
    {
        let task = held.getattr("task")?;
        if !task.call_method0("done")?.is_truthy()? {
            return Ok(Some(task));
        }
        receipt_rollback_done(undo, &task)?;
    } else if accepted(error)?.is_none() {
        undo.call0()?;
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn receipt_rollback_done(undo: &Value<'_>, task: &Value<'_>) -> PyResult<()> {
    if rejected(task)? {
        undo.call0()?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn agent_request_args(
    args: &Dict<'_>,
    request: &Value<'_>,
    aid: i64,
    engine: &Value<'_>,
    require: &Value<'_>,
    invalid: &str,
) -> PyResult<Option<String>> {
    if let Some(chat) = args.get_item("chat")? {
        let window = request
            .getattr("headers")?
            .call_method1("get", ("x-studio-window",))?;
        if !window.is_none() {
            if bridge_window(&window).is_none() {
                return Ok(Some("неверный идентификатор окна".to_owned()));
            }
            args.set_item("window", window)?;
        }
        let selected = engine.call1((request, aid, chat))?;
        if !selected.eq("claude")? {
            require.call1((aid, &selected))?;
            args.set_item("engine", selected)?;
        }
    }
    Ok((!bridge_arguments(args)?).then(|| invalid.to_owned()))
}

#[pyfunction]
pub(super) fn agent_request_start(
    link: &Value<'_>,
    args: &Dict<'_>,
    reads: (bool, bool),
    uid: i64,
    owner: i64,
    available: &Value<'_>,
) -> PyResult<bool> {
    let (catalog, metadata) = reads;
    if catalog
        && link
            .getattr("hello")?
            .call_method1("get", ("studio",))?
            .is_truthy()?
        && available.call1((uid, owner))?.is_truthy()?
    {
        args.set_item("include_studio", true)?;
    }
    if metadata {
        let n = link.getattr("metadata_reads")?.extract::<usize>()?;
        if n >= 4 {
            return Ok(false);
        }
        link.setattr("metadata_reads", n + 1)?;
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn agent_request_result<'py>(
    data: &Dict<'py>,
    op: &str,
    catalog: bool,
    scope: &Value<'py>,
    identity: (i64, i64, i64),
    available: &Value<'py>,
    projects: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let (uid, owner, aid) = identity;
    let hide = catalog
        && data
            .get_item("items")?
            .is_some_and(|items| items.is_instance_of::<PyList>())
        && !available.call1((uid, owner))?.is_truthy()?;
    let allowed = if scope.is_none() {
        None
    } else if matches!(op, "projects" | "activity") {
        Some(projects.call1((uid, aid))?)
    } else {
        Some(scope.clone())
    };
    bridge_visible(data, op, hide, allowed.as_ref())
}

type Recovery<'py> = (Dict<'py>, bool, Option<f64>, Option<Dict<'py>>);

#[pyfunction]
pub(super) fn recovered_event<'py>(
    link: &Value<'py>,
    item: &Dict<'py>,
    cards: &Dict<'py>,
    words: (Dict<'py>, Dict<'py>),
    phone: &Value<'py>,
    now: &Value<'py>,
    limit: f64,
) -> PyResult<Option<Recovery<'py>>> {
    let status = item.as_any().get_item("status")?;
    let (ask, done) = words;
    if link
        .getattr("hello")?
        .call_method1("get", ("android_v1",))?
        .is_truthy()?
        && !phone
            .call1((link, item, done.contains(&status)?))?
            .is_truthy()?
    {
        return Ok(None);
    }
    let question = ask.contains(&status)?;
    let held = cards.get_item((
        link.getattr("agent_id")?,
        item.as_any().get_item("project")?,
        item.as_any().get_item("chat")?,
    ))?;
    let (card, notify) = completion_notice(
        item,
        held.as_ref().map(|h| h.cast::<PyDict>()).transpose()?,
        question,
    )?;
    let Some(card) = card else { return Ok(None) };
    if question {
        return Ok(Some((card, notify, None, None)));
    }
    // Возраст из JSON может быть целым больше диапазона f64.
    let age = item.as_any().get_item("ago")?;
    let bounded = if age.gt(limit)? {
        limit
    } else {
        age.extract::<f64>()?
    };
    let finished = now.call0()?.extract::<f64>()? - bounded;
    let frame = item.copy()?;
    frame.set_item("e", obj!(item.py(),"status"=>status))?;
    Ok(Some((card, notify, Some(finished), Some(frame))))
}

#[pyfunction]
pub(super) fn agent_session_valid(
    row: &Value<'_>,
    now: f64,
    while_locked: bool,
    locked: &Value<'_>,
    digest: &Value<'_>,
) -> PyResult<bool> {
    Ok(!row.is_none()
        && !row.get_item("disabled")?.is_truthy()?
        && row.get_item("expires")?.gt(now)?
        && (while_locked || !locked.call1((digest, "code"))?.is_truthy()?))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(receipt_finished, m)?)?;
    m.add_function(wrap_pyfunction!(receipt_retry, m)?)?;
    m.add_function(wrap_pyfunction!(receipt_rollback, m)?)?;
    m.add_function(wrap_pyfunction!(receipt_rollback_done, m)?)?;
    m.add_function(wrap_pyfunction!(agent_request_args, m)?)?;
    m.add_function(wrap_pyfunction!(agent_request_start, m)?)?;
    m.add_function(wrap_pyfunction!(agent_request_result, m)?)?;
    m.add_function(wrap_pyfunction!(recovered_event, m)?)?;
    m.add_function(wrap_pyfunction!(agent_session_valid, m)?)?;
    Ok(())
}
