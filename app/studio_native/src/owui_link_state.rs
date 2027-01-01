//! Переходы состояния соединения Open WebUI. Цикл сети и ожидание остаются в asyncio.
use crate::{
    owui_delivery::owui_untrack,
    owui_events::owui_settle,
    owui_flow::owui_silence,
    owui_session::{owui_link_update, owui_rekey, owui_waiting},
    owui_socket::{
        owui_drop_waiting, owui_link_failure, owui_signal, owui_transfer_link, owui_watcher_close,
    },
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type Dict<'py> = Bound<'py, PyDict>;
type AwaitLink<'py> = (Option<Obj<'py>>, Option<Obj<'py>>);

#[pyfunction]
pub(crate) fn owui_reconnect(
    link: &Obj<'_>,
    pause: u64,
    cap: u64,
) -> PyResult<Option<(u64, bool)>> {
    if link.call_method0("_idle")?.is_truthy()? {
        return Ok(None);
    }
    let wake = link.getattr("wake")?;
    let wait = !wake.call_method0("is_set")?.is_truthy()?;
    if !wait {
        wake.call_method0("clear")?;
    }
    let delay = if pause == 0 {
        1
    } else {
        pause.saturating_mul(2).min(cap)
    };
    Ok(Some((delay, wait)))
}

#[pyfunction]
fn owui_hurry(link: &Obj<'_>) -> PyResult<()> {
    if matches!(
        link.getattr("state")?.extract::<&str>()?,
        "down" | "unsupported"
    ) {
        link.getattr("wake")?.call_method0("set")?;
    }
    Ok(())
}

#[pyfunction]
fn owui_link_released(link: &Obj<'_>, now: &Obj<'_>) -> PyResult<()> {
    if !link.getattr("watchers")?.is_truthy()? && !link.getattr("turns")?.is_truthy()? {
        link.setattr("since", now.call0()?)?;
    }
    Ok(())
}

#[pyfunction]
fn owui_start_link<'py>(
    link: &Obj<'py>,
    acc: &Obj<'py>,
    now: &Obj<'py>,
    offline: &Obj<'py>,
    silence: &Obj<'py>,
    event: &Obj<'py>,
) -> PyResult<()> {
    let py = link.py();
    link.setattr("acc", acc)?;
    link.setattr("watchers", PyList::empty(py))?;
    for field in ["turns", "started", "inactive"] {
        link.setattr(field, PyDict::new(py))?;
    }
    link.setattr("since", now)?;
    link.setattr("state", "connecting")?;
    for field in ["shown", "sid", "transport", "sent_token"] {
        link.setattr(field, py.None())?;
    }
    link.setattr("refusal", (503, offline))?;
    link.setattr("silence", silence)?;
    link.setattr("settled", event.call0()?)?;
    link.setattr("wake", event.call0()?)
}

#[pyfunction]
fn owui_switch_link(link: &Obj<'_>, state: &str) -> PyResult<()> {
    link.setattr("state", state)?;
    if let Some(event) = owui_link_update(state, &link.getattr("shown")?)? {
        link.setattr("shown", event.as_any().get_item("state")?)?;
        link.call_method1("publish", (event,))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn owui_refuse_link<'py>(
    link: &Obj<'py>,
    error: &Obj<'py>,
    closed: &Obj<'py>,
) -> PyResult<(&'static str, Option<Obj<'py>>)> {
    let status = error.getattr("status_code")?.extract::<u16>()?;
    let detail = error.getattr("detail")?;
    let (stage, code) = owui_link_failure(status, &detail)?;
    link.setattr("refusal", (status, detail))?;
    if stage == "closed" {
        for watcher in link.getattr("watchers")?.try_iter()? {
            owui_watcher_close(&watcher?, closed)?;
        }
    } else {
        link.call_method1("_set", (stage,))?;
    }
    Ok((stage, code))
}

#[pyfunction]
pub(crate) fn owui_settled(link: &Obj<'_>, event: &Obj<'_>) -> PyResult<()> {
    let previous = link.getattr("settled")?;
    link.setattr("settled", event.call0()?)?;
    previous.call_method0("set")?;
    Ok(())
}

#[pyfunction]
pub(super) fn owui_open_frame(
    py: Python<'_>,
    opening: &str,
    low: f64,
    high: f64,
    default: f64,
) -> PyResult<Option<f64>> {
    opening
        .strip_prefix('0')
        .map(|frame| owui_silence(py, frame, low, high, default))
        .transpose()
}

#[pyfunction]
fn owui_release_event<'py>(
    link: &Obj<'py>,
    waiting: &Dict<'py>,
    event: &Dict<'py>,
    now: &Obj<'py>,
    push: &Obj<'py>,
) -> PyResult<()> {
    let py = link.py();
    let account = link.getattr("acc")?;
    let aid = account.getattr("id")?;
    let uid = account.getattr("user_id")?;
    owui_waiting(waiting, event, &aid, &uid, now)?;
    let (released, notice) = owui_settle(
        event,
        link.getattr("turns")?.cast()?,
        link.getattr("started")?.cast()?,
        link.getattr("inactive")?.cast()?,
        now,
    )?;
    if !released {
        return Ok(());
    }
    if let Some(kind) = notice {
        let (words, href, id) = owui_signal(
            &aid,
            event,
            &PyString::new(py, kind),
            &push.getattr("DECISION_NOTICE")?,
            &push.getattr("CHAT_NOTICES")?,
        )?;
        let options = obj!(py,"title"=>push.getattr("OWUI_TITLE")?,"quiet"=>true,"kind"=>kind);
        push.call_method("notify_later", (uid, words, href, id), Some(&options))?;
    }
    link.call_method0("_released")?;
    Ok(())
}

#[pyfunction]
pub(super) fn owui_publish_events(link: &Obj<'_>, events: &Obj<'_>) -> PyResult<()> {
    for event in events.try_iter()? {
        let event = event?;
        link.call_method1("_release", (&event,))?;
        link.call_method1("publish", (event,))?;
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn owui_await_link<'py>(link: &Obj<'py>, now: &Obj<'py>) -> PyResult<AwaitLink<'py>> {
    if now.gt(link.getattr("since")?)? {
        link.setattr("since", now)?;
    }
    let state = link.getattr("state")?;
    if state.eq("up")? && link.getattr("sid")?.is_truthy()? {
        return Ok((Some(link.getattr("sid")?), None));
    }
    if state.eq("relogin")? {
        return Ok((None, None));
    }
    let settled = link.getattr("settled")?;
    link.call_method0("hurry")?;
    Ok((None, Some(settled)))
}

#[pyfunction]
fn owui_set_chat(link: &Obj<'_>, message: &Obj<'_>, chat: &Obj<'_>) -> PyResult<()> {
    if !link.is_none()
        && owui_rekey(
            link.getattr("turns")?.cast()?,
            link.getattr("started")?.cast()?,
            link.getattr("inactive")?.cast()?,
            message,
            chat,
        )?
    {
        owui_untrack(link, message)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn owui_detach_link<'py>(
    links: &Dict<'py>,
    waiting: &Dict<'py>,
    aid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    owui_drop_waiting(waiting, aid)?;
    links.call_method1("pop", (aid, links.py().None()))
}

#[pyfunction]
pub(super) fn owui_replace_link<'py>(
    links: &Dict<'py>,
    acc: &Obj<'py>,
    create: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let aid = acc.getattr("id")?;
    let Some(previous) = links.get_item(&aid)?.filter(|v| !v.is_none()) else {
        return Ok(None);
    };
    let replacement = create.call1((acc,))?;
    links.set_item(&aid, &replacement)?;
    owui_transfer_link(&previous, &replacement)?;
    replacement.call_method1("_set", ("down",))?;
    Ok(Some(previous))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owui_reconnect, m)?)?;
    m.add_function(wrap_pyfunction!(owui_hurry, m)?)?;
    m.add_function(wrap_pyfunction!(owui_link_released, m)?)?;
    m.add_function(wrap_pyfunction!(owui_start_link, m)?)?;
    m.add_function(wrap_pyfunction!(owui_switch_link, m)?)?;
    m.add_function(wrap_pyfunction!(owui_refuse_link, m)?)?;
    m.add_function(wrap_pyfunction!(owui_settled, m)?)?;
    m.add_function(wrap_pyfunction!(owui_open_frame, m)?)?;
    m.add_function(wrap_pyfunction!(owui_release_event, m)?)?;
    m.add_function(wrap_pyfunction!(owui_publish_events, m)?)?;
    m.add_function(wrap_pyfunction!(owui_await_link, m)?)?;
    m.add_function(wrap_pyfunction!(owui_set_chat, m)?)?;
    m.add_function(wrap_pyfunction!(owui_detach_link, m)?)?;
    m.add_function(wrap_pyfunction!(owui_replace_link, m)?)?;
    Ok(())
}
