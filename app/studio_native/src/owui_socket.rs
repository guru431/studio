//! Переходы соединения, рабочие токены и завершение отправки Open WebUI.
use crate::owui_events::owui_session_id;
use crate::owui_flow::owui_frame;
use crate::owui_session::{owui_id_valid, owui_wire_refusal};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn owui_socket_action<'py>(
    frame: &str,
    connecting: bool,
    refusal: &Value<'py>,
) -> PyResult<(&'static str, Option<Value<'py>>)> {
    let py = refusal.py();
    if frame == "2" {
        return Ok(("ping", None));
    }
    if frame.starts_with("44") || frame.starts_with("41") || frame.starts_with('1') {
        return Ok(("drop", None));
    }
    if connecting {
        if let Some(raw) = frame.strip_prefix("40") {
            return Ok(("connected", owui_session_id(py, raw)?));
        }
    } else if let Some(raw) = frame.strip_prefix("42") {
        let (callback, events) = owui_frame(py, raw)?;
        if callback.is_empty() {
            return Ok(("events", Some(PyList::new(py, events)?.into_any())));
        }
        let response = owui_wire_refusal(&callback, refusal)?;
        return Ok(("refuse", Some(response.into_bound_py_any(py)?)));
    }
    Ok(("ignore", None))
}

#[pyfunction]
pub(super) fn owui_link_failure<'py>(
    status: u16,
    detail: &Value<'py>,
) -> PyResult<(&'static str, Option<Value<'py>>)> {
    let code = match detail.cast::<PyDict>() {
        Ok(d) => d.get_item("code")?,
        Err(_) => None,
    };
    let label = code.as_ref().and_then(|v| v.extract::<&str>().ok());
    let next = match (status, label) {
        (404, _) | (_, Some("not_found")) => "closed",
        (_, Some("relogin")) => "relogin",
        (_, Some("unsupported")) => "unsupported",
        _ => "down",
    };
    Ok((next, code))
}

#[pyfunction]
pub(super) fn owui_resume_tasks(
    turns: &Dict<'_>,
    started: &Dict<'_>,
    pending: &Value<'_>,
    status: u16,
    body: &Dict<'_>,
) -> PyResult<()> {
    if status != 404
        && !(status == 200
            && body
                .get_item("task_ids")?
                .and_then(|v| v.cast_into::<PyList>().ok())
                .is_some_and(|ids| ids.is_empty()))
    {
        return Ok(());
    }
    // Удаляем снимок до запроса. За это время мог начаться новый ход того же чата.
    for mid in pending.try_iter()? {
        let mid = mid?;
        for map in [turns, started] {
            if map.contains(&mid)? {
                map.del_item(&mid)?;
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn owui_transfer_link(previous: &Value<'_>, replacement: &Value<'_>) -> PyResult<()> {
    for key in ["watchers", "turns", "since", "shown", "started", "inactive"] {
        replacement.setattr(key, previous.getattr(key)?)?;
    }
    for key in ["started", "inactive", "turns"] {
        previous.setattr(key, PyDict::new(previous.py()))?;
    }
    previous.setattr("watchers", PyList::empty(previous.py()))
}

#[pyfunction]
pub(super) fn owui_drop_waiting(waiting: &Dict<'_>, aid: &Value<'_>) -> PyResult<()> {
    let mut keys = Vec::new();
    for (key, _) in waiting {
        if key.get_item(0)?.eq(aid)? {
            keys.push(key);
        }
    }
    for key in keys {
        waiting.del_item(key)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn owui_cached_token<'py>(
    current: &Value<'py>,
    now: &Value<'py>,
    ahead: f64,
    force: bool,
    stale: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if !current.is_truthy()? {
        return Ok(None);
    }
    let token = current.get_item(0)?;
    if (!force && current.get_item(1)?.extract::<f64>()? - now.call0()?.extract::<f64>()? >= ahead)
        || (!stale.is_none() && !token.eq(stale)?)
    {
        return Ok(Some(token));
    }
    Ok(None)
}

#[pyfunction]
pub(crate) fn owui_draft_cleanup<'py>(
    aid: &Value<'py>,
    items: &Bound<'py, PyList>,
    status: Option<u16>,
) -> PyResult<Option<(String, Bound<'py, PyList>)>> {
    if items.is_empty() || matches!(status, Some(400 | 401 | 403 | 404 | 413 | 422)) {
        return Ok(None);
    }
    let args = PyList::new(aid.py(), [aid])?;
    for item in items {
        args.append(item.get_item("id")?)?;
    }
    let marks = vec!["?"; items.len()].join(", ");
    Ok(Some((
        format!("DELETE FROM owui_file_drafts WHERE account_id = ? AND file_id IN ({marks})"),
        args,
    )))
}

#[pyfunction]
pub(crate) fn owui_sent<'py>(
    result: &Dict<'py>,
    chat: &Value<'py>,
) -> PyResult<(bool, Option<Value<'py>>)> {
    if result
        .get_item("queued")?
        .is_some_and(|v| v.is(PyBool::new(result.py(), true)))
    {
        return Ok((true, Some(chat.clone())));
    }
    if chat.is_truthy()? {
        return Ok((false, Some(chat.clone())));
    }
    let found = result.get_item("chat_id")?;
    if chat.is_none()
        && !found
            .as_ref()
            .is_some_and(|v| owui_id_valid(v, false, false))
    {
        return Ok((false, None));
    }
    Ok((false, found))
}

#[pyfunction]
pub(super) fn owui_signal<'py>(
    account: &Value<'py>,
    event: &Value<'py>,
    notice: &Value<'py>,
    ask: &Value<'py>,
    notices: &Value<'py>,
) -> PyResult<(Value<'py>, String, Value<'py>)> {
    let words = if notice.eq("ask")? {
        ask.clone()
    } else {
        notices.get_item(usize::from(!event.get_item("error")?.is_none()))?
    };
    Ok((
        words,
        format!("owui/{account}/{}", event.get_item("chat_id")?),
        event.get_item("message_id")?,
    ))
}

#[pyfunction]
pub(crate) fn owui_watcher_close(queue: &Value<'_>, closed: &Value<'_>) -> PyResult<()> {
    while !queue.call_method0("empty")?.is_truthy()? {
        queue.call_method0("get_nowait")?;
    }
    queue.call_method1("put_nowait", (closed,))?;
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owui_socket_action, m)?)?;
    m.add_function(wrap_pyfunction!(owui_link_failure, m)?)?;
    m.add_function(wrap_pyfunction!(owui_resume_tasks, m)?)?;
    m.add_function(wrap_pyfunction!(owui_transfer_link, m)?)?;
    m.add_function(wrap_pyfunction!(owui_drop_waiting, m)?)?;
    m.add_function(wrap_pyfunction!(owui_cached_token, m)?)?;
    m.add_function(wrap_pyfunction!(owui_draft_cleanup, m)?)?;
    m.add_function(wrap_pyfunction!(owui_sent, m)?)?;
    m.add_function(wrap_pyfunction!(owui_signal, m)?)?;
    m.add_function(wrap_pyfunction!(owui_watcher_close, m)?)?;
    Ok(())
}
