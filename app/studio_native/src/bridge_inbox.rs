//! Маршрутизация кадра, отставшие очереди и доставка уведомлений моста.
use crate::agent_exchange::{agent_notice, agent_pending};
use crate::bridge_lifecycle::{bridge_frame_json, bridge_frame_kind, bridge_push_body};
use crate::channel::reminder_due;
use crate::events::event_card;
use crate::turn_wire::response_head;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFrozenSet, PySet};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn incoming_frame<'py>(
    message: &Dict<'py>,
    pending: &Dict<'py>,
    maximum: usize,
    event: usize,
    values: usize,
) -> PyResult<Option<Dict<'py>>> {
    let py = message.py();
    let text = message
        .get_item("text")?
        .unwrap_or_else(|| py.None().into_bound(py));
    if let Some(id) = response_head(&text, maximum, event)? {
        if agent_pending(pending, &id.into_pyobject(py)?.into_any())?.is_none() {
            return Ok(None);
        }
    }
    bridge_frame_json(&text, values).map(Some)
}

#[pyfunction]
pub(super) fn dispatch_frame(
    link: &Value<'_>,
    frame: &Dict<'_>,
    links: &Dict<'_>,
) -> PyResult<Option<&'static str>> {
    let py = link.py();
    let Some(kind) = bridge_frame_kind(frame, link.getattr("hello")?.cast()?)? else {
        return Ok(None);
    };
    match kind {
        "res" => {
            if let Some(id) = frame.get_item("id")? {
                if let Some(fut) = agent_pending(link.getattr("pending")?.cast()?, &id)? {
                    fut.call_method1("set_result", (frame,))?;
                }
            }
            return Ok(None);
        }
        "studio_status" => {
            link.setattr("studio_verified", py.None())?;
            link.setattr("studio_warning", py.None())?;
            return Ok(None);
        }
        _ => {}
    }
    // Ответ на уже отправленный запрос допустим и при замене канала. Новые события — только с текущего.
    if !links
        .get_item(link.getattr("agent_id")?)?
        .is_some_and(|active| active.is(link))
    {
        return Ok(None);
    }
    if kind == "studio_check" {
        let n = link.getattr("studio_checks")?.extract::<usize>()?;
        if n >= 4 {
            return Err(PyValueError::new_err("studio_check"));
        }
        link.setattr("studio_checks", n + 1)?;
    }
    Ok(Some(kind))
}

#[pyfunction]
pub(super) fn stop_pending(pending: &Dict<'_>, offline: &Value<'_>) -> PyResult<()> {
    for fut in pending.values() {
        if !fut.call_method0("done")?.is_truthy()? {
            fut.call_method1("set_exception", (offline.call0()?,))?;
        }
    }
    pending.clear();
    Ok(())
}

#[pyfunction]
pub(super) fn watch_queue(
    watchers: &Dict<'_>,
    key: &Value<'_>,
    queue: &Value<'_>,
    add: bool,
) -> PyResult<()> {
    if let Some(queues) = watchers.get_item(key)? {
        let queues = queues.cast::<PySet>()?;
        if add {
            queues.add(queue)?;
        } else {
            queues.discard(queue)?;
            if queues.is_empty() {
                watchers.del_item(key)?;
            }
        }
    } else if add {
        watchers.set_item(key, PySet::new(key.py(), [queue])?)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn queue_event(
    watchers: &Dict<'_>,
    key: &Value<'_>,
    queue: &Value<'_>,
    event: &Value<'_>,
    limit: usize,
) -> PyResult<bool> {
    let ready = queue.call_method0("qsize")?.lt(limit)?;
    if ready {
        queue.call_method1("put_nowait", (("ev", event),))?;
    } else {
        watch_queue(watchers, key, queue, false)?;
        queue.call_method1("put_nowait", (("offline", queue.py().None()),))?;
    }
    Ok(ready)
}

type Notice<'py> = (Value<'py>, Dict<'py>, String, String, &'static str);
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn bridge_notification<'py>(
    link: &Value<'py>,
    frame: &Value<'py>,
    notify: bool,
    words: (Dict<'py>, Dict<'py>),
    state: (Dict<'py>, Dict<'py>, usize),
    addressee: &Value<'py>,
    watching: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<Option<Notice<'py>>> {
    let (ask, done) = words;
    let (initiators, cards, limit) = state;
    let aid = link.getattr("agent_id")?.extract::<i64>()?;
    let project = frame.get_item("project")?;
    let chat = frame.get_item("chat")?;
    let android = link
        .getattr("hello")?
        .call_method1("get", ("android_v1",))?
        .is_truthy()?;
    let body = bridge_push_body(
        frame,
        link.getattr("name")?.extract()?,
        android,
        &ask,
        &done,
    )?;
    let finished = frame.get_item("e")?.get_item("k")?.eq("done")?;
    let none = link.py().None().into_bound(link.py());
    // Получатель определяется до снятия отметки инициатора. Отзыв доступа исключает и уведомление владельцу.
    let uid = if body.is_some() {
        addressee.call1((link, frame))?
    } else {
        none.clone()
    };
    if finished && initiators.contains((aid, &project, &chat))? {
        initiators.del_item((aid, &project, &chat))?;
    }
    event_card(
        &cards,
        aid,
        frame,
        body.as_deref().unwrap_or(&none),
        now.call0()?.extract()?,
        &ask,
        limit,
    )?;
    let Some(body) = body else { return Ok(None) };
    if !notify || uid.is_none() || watching.call1((aid, &chat, &uid, &project))?.is_truthy()? {
        return Ok(None);
    }
    let (href, tag) = agent_notice(aid, project.extract()?, chat.extract()?);
    Ok(Some((
        uid,
        body,
        href,
        tag,
        if finished { "done" } else { "ask" },
    )))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn reminder_targets<'py>(
    cards: &Dict<'py>,
    key: &Value<'py>,
    card: &Value<'py>,
    uid: &Value<'py>,
    watching: &Value<'py>,
    settings: (Value<'py>, Value<'py>),
    now: f64,
    limit: usize,
) -> PyResult<Option<(String, String, Value<'py>)>> {
    if uid.is_none() {
        cards.del_item(key)?;
        return Ok(None);
    }
    let aid = key.get_item(0)?.extract::<i64>()?;
    let chat = key.get_item(2)?;
    if watching
        .call1((aid, &chat, uid, key.get_item(1)?))?
        .is_truthy()?
    {
        card.set_item("seen", now)?;
        return Ok(None);
    }
    let intervals = settings.0.call1((uid,))?;
    let muted = settings.1.call1((uid, "ask"))?;
    let due = reminder_due(card, intervals.cast()?, &muted, now, limit)?;
    if due.is_empty() {
        return Ok(None);
    }
    let (href, tag) = agent_notice(aid, card.get_item("project")?.extract()?, chat.extract()?);
    let skip = PyFrozenSet::new(card.py(), intervals.cast::<PyDict>()?.keys())?
        .call_method1("difference", (due,))?;
    Ok(Some((href, tag, skip)))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(incoming_frame, m)?)?;
    m.add_function(wrap_pyfunction!(dispatch_frame, m)?)?;
    m.add_function(wrap_pyfunction!(stop_pending, m)?)?;
    m.add_function(wrap_pyfunction!(watch_queue, m)?)?;
    m.add_function(wrap_pyfunction!(queue_event, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_notification, m)?)?;
    m.add_function(wrap_pyfunction!(reminder_targets, m)?)?;
    Ok(())
}
