//! Один канал Engine.IO на учётку. Сокет и таймеры принадлежат циклу asyncio.
use crate::{
    owui_accounts::owui_account_version,
    owui_link_state::{owui_open_frame, owui_publish_events, owui_refuse_link},
    owui_session::owui_wire_token,
    owui_socket::{owui_resume_tasks, owui_socket_action},
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet, PyString, PyTuple};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Step<'py> = (Option<Obj<'py>>, Option<Bound<'py, PySet>>);

#[path = "owui_channel.rs"]
mod channel;
pub(super) use channel::owui_join;

#[pyfunction]
fn owui_socket_target<'py>(
    target: &Obj<'py>,
    headers: &Obj<'py>,
    timeout: f64,
    maximum: usize,
) -> PyResult<(String, Bound<'py, PyDict>)> {
    let py = target.py();
    let ssl = target.getattr("ssl")?;
    let scheme = if ssl.is_none() { "ws" } else { "wss" };
    let url = format!(
        "{scheme}://{}{}",
        target.getattr("host_header")?,
        target.getattr("path")?
    );
    let params = obj!(py, "host"=>target.getattr("host")?, "port"=>target.getattr("port")?,
        "additional_headers"=>headers,"user_agent_header"=>py.None(),"proxy"=>py.None(),
        "open_timeout"=>timeout, "close_timeout"=>2, "max_size"=>maximum);
    if !ssl.is_none() {
        params.set_item("ssl", ssl)?;
    }
    let hostname = target.getattr("server_hostname")?;
    if hostname.is_truthy()? {
        params.set_item("server_hostname", hostname)?;
    }
    Ok((url, params))
}

#[pyfunction]
pub(crate) fn owui_socket_account<'py>(
    db: &Obj<'py>,
    link: &Obj<'py>,
    version: &Obj<'py>,
    replace: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let acc = link.getattr("acc")?;
    if version.eq(acc.getattr("version")?)? {
        return Ok(acc);
    }
    owui_account_version(db, version, &acc.getattr("id")?)?;
    let current = replace.call((acc,), Some(&obj!(db.py(), "version"=>version)))?;
    link.setattr("acc", &current)?;
    Ok(current)
}

#[pyfunction]
pub(crate) fn owui_socket_auth<'py>(
    acc: &Obj<'py>,
    status: u16,
    relogin: &Obj<'py>,
    offline: Pair<'py>,
    log: &Obj<'py>,
) -> PyResult<()> {
    // Только что обновлённый токен отклонён и в REST. Повторять ротацию нельзя.
    if status == 401 {
        return Err(PyErr::from_value(
            relogin.call1((acc.getattr("id")?, "токен после обновления отвергнут"))?,
        ));
    }
    if status != 200 {
        log.call_method1(
            "info",
            (
                "owui %d: проверка токена — код %d",
                acc.getattr("id")?,
                status,
            ),
        )?;
        return Err(PyErr::from_value(offline.0.call1((503, offline.1))?));
    }
    Ok(())
}

#[pyfunction]
fn owui_socket_open(
    link: &Obj<'_>,
    frame: &str,
    token: &Obj<'_>,
    limits: (f64, f64, f64),
    dropped: &Obj<'_>,
) -> PyResult<String> {
    let Some(silence) = owui_open_frame(link.py(), frame, limits.0, limits.1, limits.2)? else {
        return Err(PyErr::from_value(dropped.call1(("open",))?));
    };
    link.setattr("silence", silence)?;
    owui_wire_token(token, false)
}

#[pyfunction]
fn owui_socket_step<'py>(
    link: &Obj<'py>,
    frame: &str,
    joining: Option<&Obj<'py>>,
    refusal: &Obj<'py>,
    dropped: &Obj<'py>,
) -> PyResult<Step<'py>> {
    let py = link.py();
    let (action, data) = owui_socket_action(frame, joining.is_some(), refusal)?;
    match action {
        "ping" => return Ok((Some(PyString::new(py, "3").into_any()), None)),
        "drop" => {
            let stage = if joining.is_some() {
                "connect"
            } else {
                "closed"
            };
            return Err(PyErr::from_value(dropped.call1((stage,))?));
        }
        "connected" => {
            let (Some(sid), Some(token)) = (data, joining) else {
                return Err(PyErr::from_value(dropped.call1(("sid",))?));
            };
            link.setattr("sid", sid)?;
            link.setattr("sent_token", token)?;
            // Снимок чатов на момент подключения. Список ответов каждого чата
            // снимается позже, непосредственно перед запросом о его заданиях.
            let chats = PySet::empty(py)?;
            for (_, chat) in link.getattr("turns")?.cast::<PyDict>()? {
                if !chat.eq("")? {
                    chats.add(chat)?;
                }
            }
            return Ok((None, Some(chats)));
        }
        "refuse" => return Ok((data, None)),
        "events" => {
            if let Some(events) = data {
                owui_publish_events(link, &events)?;
            }
        }
        _ => {}
    }
    Ok((None, None))
}

#[pyfunction]
fn owui_socket_resume(
    link: &Obj<'_>,
    pending: &Obj<'_>,
    response: &Obj<'_>,
    read: &Obj<'_>,
) -> PyResult<()> {
    let status = response.getattr("status_code")?.extract::<u16>()?;
    let body = if status == 200 {
        read.call1((response,))?.cast_into::<PyDict>()?
    } else {
        PyDict::new(link.py())
    };
    owui_resume_tasks(
        link.getattr("turns")?.cast()?,
        link.getattr("started")?.cast()?,
        pending,
        status,
        &body,
    )
}

#[pyfunction]
pub(crate) fn owui_socket_failed<'py>(
    link: &Obj<'py>,
    error: &Obj<'py>,
    classes: Pair<'py>,
    issues: Pair<'py>,
    closed: &Obj<'py>,
    log: &Obj<'py>,
) -> PyResult<bool> {
    let aid = link.getattr("acc")?.getattr("id")?;
    if error.is_instance(&classes.0)? {
        let (stage, code) = owui_refuse_link(link, error, closed)?;
        match stage {
            "closed" => return Ok(false),
            "relogin" => {}
            _ => {
                log.call_method1("info", ("owui %d: нет соединения (%s)", aid, code))?;
                return Ok(true);
            }
        }
    } else if error.is_instance(&classes.1)? {
        link.setattr("refusal", (409, issues.0))?;
        link.call_method1("_set", ("relogin",))?;
    } else {
        link.setattr("refusal", (503, issues.1))?;
        link.call_method1("_set", ("down",))?;
        log.call_method1(
            "info",
            (
                "owui %d: соединение оборвано (%s)",
                aid,
                error.get_type().name()?,
            ),
        )?;
        return Ok(true);
    }
    log.call_method1(
        "info",
        ("owui %d: соединение закрыто — нужен вход заново", aid),
    )?;
    Ok(false)
}

#[pyfunction]
pub(crate) fn owui_socket_session<'py>(
    link: &Obj<'py>,
    exception: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if link.getattr("state")?.eq("up")? && link.getattr("sid")?.is_truthy()? {
        return link.getattr("sid");
    }
    Err(PyErr::from_value(
        exception.call1(link.getattr("refusal")?.cast::<PyTuple>()?)?,
    ))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    channel::register(m)?;
    m.add_function(wrap_pyfunction!(owui_socket_target, m)?)?;
    m.add_function(wrap_pyfunction!(owui_socket_account, m)?)?;
    m.add_function(wrap_pyfunction!(owui_socket_auth, m)?)?;
    m.add_function(wrap_pyfunction!(owui_socket_open, m)?)?;
    m.add_function(wrap_pyfunction!(owui_socket_step, m)?)?;
    m.add_function(wrap_pyfunction!(owui_socket_resume, m)?)?;
    m.add_function(wrap_pyfunction!(owui_socket_failed, m)?)?;
    m.add_function(wrap_pyfunction!(owui_socket_session, m)?)?;
    Ok(())
}
