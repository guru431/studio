//! Ограничения маршрутов Cleaner и журнал отправленных сообщений.
use crate::{
    cleaner_tickets::cleaner_journal,
    gateway::{cleaner_refusal, cleaner_words},
    sqlite::Obj,
    tool_policy::forced_cleaner_issue,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;
type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Target<'py> = (Obj<'py>, String, Dict<'py>, bool);

#[pyfunction]
pub(super) fn cleaner_studio_token<'py>(
    request: &Obj<'py>,
    address: &Obj<'py>,
    automatic: &Obj<'py>,
    allowed: &Obj<'py>,
    access: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if address.ne(automatic)? || !allowed.call1((address,))?.is_truthy()? {
        return Err(PyErr::from_value(refused.call1((
            "Настройте доверенный адрес Cleaner для входа через Studio",
        ))?));
    }
    let token = access.call1((request.getattr("state")?.getattr("digest")?,))?;
    if token.is_none() {
        return Err(PyErr::from_value(
            refused.call1(("Откройте сессию Studio заново", 401))?,
        ));
    }
    Ok(token)
}

#[pyfunction]
pub(super) fn cleaner_web_access(only: bool, conn: &Obj<'_>) -> PyResult<bool> {
    Ok(!only || (!conn.is_none() && conn.getattr("routed")?.is_truthy()?))
}

#[pyfunction]
pub(super) fn cleaner_forced_message<'py>(
    conn: &Obj<'py>,
    section: &Obj<'py>,
    model: &Obj<'py>,
    forced: bool,
    supported: &Obj<'py>,
    hooks: Triple<'py>,
    messages: &Dict<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if !forced {
        return Ok(None);
    }
    let (outside, routes, local) = hooks;
    let issue = forced_cleaner_issue(
        conn,
        section,
        model,
        supported.contains(section)?,
        outside.call1((conn,))?.is_truthy()?,
        &routes,
        &local,
    )?;
    messages.get_item(issue)
}

#[pyfunction]
pub(super) fn cleaner_dialog_route<'py>(
    uid: &Obj<'py>,
    connection_id: &Obj<'py>,
    get: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<bool> {
    if connection_id.is_none() {
        return Ok(false);
    }
    let result = get
        .call((uid, connection_id), Some(&obj!(uid.py(),"gate"=>false)))
        .and_then(|conn| conn.getattr("routed")?.is_truthy());
    match result {
        Err(err) if err.matches(uid.py(), error)? => Ok(false),
        result => result,
    }
}

#[pyfunction]
pub(super) fn cleaner_check_delivery<'py>(
    conn: &Obj<'py>,
    section: &Obj<'py>,
    model: &Obj<'py>,
    protected_ocr: bool,
    hooks: Pair<'py>,
    words: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<()> {
    let (forced, outside) = hooks;
    let message = forced.call1((conn, section, model))?;
    let (code, text) = if !message.is_none() {
        ("cleaner_forced", message)
    } else if protected_ocr && outside.call1((conn,))?.is_truthy()? {
        ("cleaner_ocr", words.clone())
    } else {
        return Ok(());
    };
    let detail = obj!(conn.py(),"code"=>code,"message"=>text);
    Err(PyErr::from_value(error.call1((409, detail))?))
}

#[pyfunction]
pub(super) fn cleaner_ready(config: &Obj<'_>) -> PyResult<bool> {
    Ok(config.get_item("base_url")?.is_truthy()? && config.get_item("key")?.is_truthy()?)
}

#[pyfunction]
pub(super) fn cleaner_request_target<'py>(
    config: &Obj<'py>,
    conn: &Obj<'py>,
    prefix: &str,
    path: &str,
    remote: &Obj<'py>,
    hold: &Obj<'py>,
    hooks: Pair<'py>,
) -> PyResult<(Obj<'py>, String, Obj<'py>)> {
    let base = config.get_item("base_url")?;
    let gateway = hooks.0.call1((&base,))?;
    let url = format!("{base}{prefix}{path}");
    let headers = hooks.1.call1((config, conn, remote, hold))?;
    Ok((gateway, url, headers))
}

#[pyfunction]
pub(super) fn cleaner_failure_words(
    response: &Obj<'_>,
    conn: &Obj<'_>,
    upstream: &Obj<'_>,
    role: &str,
    key_refused: &str,
) -> PyResult<String> {
    let body = upstream.call_method1("json_body", (response,))?;
    if cleaner_refusal(&body).is_some() {
        return cleaner_words(
            response.getattr("status_code")?.extract()?,
            &body,
            role,
            key_refused,
        );
    }
    upstream
        .call_method1("gateway_error", (response, conn))?
        .extract()
}

#[pyfunction]
pub(super) fn cleaner_network_error(
    exc: &Obj<'_>,
    seconds: &Obj<'_>,
    http: &Obj<'_>,
    unavailable: &str,
) -> PyResult<String> {
    if exc.is_instance(&http.getattr("TimeoutException")?)? {
        return Ok(format!(
            "Cleaner не ответил за {} с",
            seconds.call_method1("__format__", ("g",))?
        ));
    }
    if exc.is_instance(&http.getattr("ConnectError")?)? {
        return Ok(unavailable.to_owned());
    }
    Ok(format!(
        "связь с Cleaner оборвалась: {}",
        exc.get_type().name()?
    ))
}

#[pyfunction]
pub(crate) fn cleaner_journal_target<'py>(
    value: &str,
    shared_mark: &str,
    admin: bool,
    settings: &Obj<'py>,
    template: &Obj<'py>,
    header: &Obj<'py>,
    unset: &Obj<'py>,
) -> PyResult<Option<Target<'py>>> {
    let Some((remote, rid, shared)) = cleaner_journal(value, shared_mark) else {
        return Ok(None);
    };
    let config = settings.call0()?;
    if !cleaner_ready(&config)? {
        return Err(PyErr::from_value(unset.call0()?));
    }
    let base = config.get_item("base_url")?;
    let py = base.py();
    let path = template.call_method("format", (), Some(&obj!(py,"chat"=>remote,"request"=>rid)))?;
    let url = format!("{base}{path}");
    let headers = PyDict::new(py);
    headers.set_item(header, config.get_item("key")?)?;
    Ok(Some((base, url, headers, shared && !admin)))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cleaner_studio_token, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_web_access, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_forced_message, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_dialog_route, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_check_delivery, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_ready, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_request_target, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_failure_words, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_network_error, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_journal_target, m)?)?;
    Ok(())
}
