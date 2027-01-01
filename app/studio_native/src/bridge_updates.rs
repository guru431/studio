//! Переходы канала от рукопожатия до досылки событий при переподключении.
use crate::agent_turns::sync_intent;
use crate::bridge_events::bridge_recover_batch;
use crate::bridge_inbox::{bridge_notification, incoming_frame};
use crate::channel::bridge_runtime;
use crate::hello::bridge_hello;
use crate::sqlite::Obj;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type Tuple<'py> = Bound<'py, PyTuple>;
type Maps<'py> = (Dict<'py>, Dict<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type SyncAction<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, bool);

#[pyfunction]
pub(super) fn bridge_handshake<'py>(
    frame: &Obj<'py>,
    flags: &Tuple<'py>,
    catalogs: &Dict<'py>,
    features: &Dict<'py>,
    reasons: &Tuple<'py>,
    engines: &Tuple<'py>,
    errors: (Obj<'py>, Obj<'py>),
) -> PyResult<Dict<'py>> {
    let (version, protocol) = errors;
    let result = bridge_hello(frame, flags, catalogs, features, reasons, &version)
        .and_then(|hello| bridge_runtime(frame.cast()?, &hello, engines));
    match result {
        Err(e) if e.is_instance_of::<PyValueError>(frame.py()) => {
            Err(PyErr::from_value(protocol.call1(("hello",))?))
        }
        other => other,
    }
}

#[pyfunction]
pub(super) fn bridge_socket_frame<'py>(
    message: &Dict<'py>,
    link: &Obj<'py>,
    limits: (usize, usize, usize),
    disconnect: &Obj<'py>,
    protocol: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    if message
        .call_method1("get", ("type",))?
        .eq("websocket.disconnect")?
    {
        let code = message.call_method1("get", ("code", 1000))?;
        return Err(PyErr::from_value(disconnect.call1((code,))?));
    }
    let (size, event, values) = limits;
    match incoming_frame(
        message,
        link.getattr("pending")?.cast()?,
        size,
        event,
        values,
    ) {
        Err(e) if e.is_instance_of::<PyValueError>(message.py()) => Err(PyErr::from_value(
            protocol.call1((e.value(message.py()).str()?,))?,
        )),
        other => other,
    }
}

#[pyfunction]
pub(super) fn bridge_reconnected<'py>(
    link: &Obj<'py>,
    frame: &Obj<'py>,
    state: Maps<'py>,
    words: Maps<'py>,
    callbacks: Four<'py>,
    now: &Obj<'py>,
    limits: (usize, f64),
) -> PyResult<Option<(bool, usize)>> {
    let (links, cards) = state;
    if !links
        .get_item(link.getattr("agent_id")?)?
        .is_some_and(|active| active.is(link))
    {
        return Ok(None);
    }
    let items = frame.call_method1("get", ("items",))?;
    if !bridge_recover_batch(link, &items, &cards, words, callbacks, now, limits)? {
        return Ok(Some((false, 0)));
    }
    Ok(Some((true, items.len()?)))
}

#[pyfunction]
pub(super) fn bridge_turn_finished<'py>(
    link: &Obj<'py>,
    frame: &Obj<'py>,
    recovered: bool,
    records: &Dict<'py>,
    kind: &Obj<'py>,
    hooks: (Obj<'py>, Obj<'py>),
    age: f64,
) -> PyResult<Option<SyncAction<'py>>> {
    let (finish, place) = hooks;
    let aid = link.getattr("agent_id")?;
    let project = frame.get_item("project")?;
    let turn = frame.call_method1("get", ("turn",))?;
    finish.call(
        (&aid, turn),
        Some(&obj!(frame.py(),"completed"=>(&project,frame.get_item("chat")?))),
    )?;
    let Some(request) = sync_intent(records, kind, &aid, frame, recovered)? else {
        return Ok(None);
    };
    let title = place.call1((link, frame))?;
    let expired = recovered && frame.get_item("ago")?.ge(age)?;
    Ok(Some((request, project, title, expired)))
}

#[pyfunction]
pub(super) fn bridge_push_event<'py>(
    link: &Obj<'py>,
    frame: &Obj<'py>,
    notify: bool,
    words: Maps<'py>,
    state: (Dict<'py>, Dict<'py>, usize),
    handlers: Four<'py>,
) -> PyResult<()> {
    let (recipient, watching, clock, push) = handlers;
    if let Some((uid, body, href, tag, kind)) = bridge_notification(
        link, frame, notify, words, state, &recipient, &watching, &clock,
    )? {
        push.call((uid, body, href, tag), Some(&obj!(link.py(),"kind"=>kind)))?;
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(bridge_handshake, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_socket_frame, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_reconnected, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_turn_finished, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_push_event, m)?)?;
    Ok(())
}
