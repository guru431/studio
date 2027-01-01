//! Все виды исходящих соединений проходят одни и те же проверки
//! назначения, маршрута Cleaner и актуальности данных подключения.
use super::{Obj, Task, Value, db};
use crate::endpoints::{endpoint_key, endpoint_named, host_header};
use crate::gateway::{deployment_failure, gateway_message};
use crate::gateway_settings::gateway_allowed;
use crate::gateway_transport::{
    gateway_allowlist, gateway_cleaner_guard, gateway_listed_url, gateway_parse_url,
    gateway_pinned_context, gateway_refusal, gateway_select_client,
};
use crate::integration_flows::{gateway_prepare, gateway_socket};
use crate::provider_checks::gateway_response_words;
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn upstream_refused_words(e: &Obj<'_>, conn: &Obj<'_>) -> PyResult<String> {
    gateway_refusal(
        e,
        conn,
        &e.py().import("upstream")?.getattr("ConnectionChanged")?,
    )
}

#[pyfunction]
fn upstream_allowlist(py: Python<'_>) -> PyResult<Obj<'_>> {
    gateway_allowlist(&db(py)?)
}

#[pyfunction]
fn upstream_entry(url: &Obj<'_>) -> PyResult<Option<String>> {
    endpoint_key(
        url,
        url.py()
            .import("upstream")?
            .getattr("DEFAULT_PORTS")?
            .cast()?,
    )
}

#[pyfunction]
fn upstream_parse<'py>(url: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let http = url.py().import("httpx")?;
    gateway_parse_url(url, &http.getattr("URL")?, &http.getattr("InvalidURL")?)
}

#[pyfunction]
fn upstream_named(url: &Obj<'_>) -> PyResult<bool> {
    Ok(endpoint_named(url.getattr("host")?.extract()?))
}

#[pyfunction]
fn upstream_allowed(url: &Obj<'_>) -> PyResult<bool> {
    let app = url.py().import("upstream")?;
    gateway_allowed(
        &app.call_method1("_parse", (url,))?,
        app.getattr("DEFAULT_PORTS")?.cast()?,
        &app.getattr("allowlist")?,
    )
}

#[pyfunction]
fn upstream_listed<'py>(conn: &Obj<'py>, url: &Obj<'py>) -> PyResult<Obj<'py>> {
    let app = url.py().import("upstream")?;
    gateway_listed_url(
        conn,
        url,
        &app.getattr("_parse")?,
        &app.getattr("is_allowed")?,
        &app.getattr("UpstreamRefused")?,
    )
}

#[pyfunction]
fn upstream_host_header(url: &Obj<'_>) -> PyResult<String> {
    host_header(url, &url.py().import("upstream")?.getattr("DEFAULT_PORTS")?)
}

#[pyfunction]
fn upstream_cleaner_only(conn: &Obj<'_>, url: &Obj<'_>) -> PyResult<()> {
    let py = conn.py();
    let app = py.import("upstream")?;
    gateway_cleaner_guard(
        conn,
        url,
        &py.import("cleaner_route")?.getattr("settings")?,
        &app.getattr("_parse")?,
        app.getattr("DEFAULT_PORTS")?.cast()?,
        &app.getattr("UpstreamRefused")?,
    )
}

#[pyfunction]
fn upstream_prepare(
    py: Python<'_>,
    conn: Value,
    url: Value,
    options: Py<PyDict>,
    keyless: bool,
    auth: Value,
) -> PyResult<Task> {
    let app = py.import("upstream")?;
    let hooks = (
        app.getattr("_cleaner_only")?.unbind(),
        app.getattr("_listed")?.unbind(),
        py.import("connections")?.getattr("token")?.unbind(),
    );
    Ok(gateway_prepare(
        conn,
        url,
        options,
        keyless,
        auth,
        hooks,
        app.getattr("public_ip")?.unbind(),
    ))
}

#[pyfunction]
fn upstream_client<'py>(conn: &Obj<'py>) -> PyResult<Obj<'py>> {
    gateway_select_client(conn, conn.py().import("state")?.as_any())
}

#[pyfunction]
fn upstream_dispatch(
    conn: Value,
    method: Value,
    url: Value,
    options: Py<PyDict>,
    keyless: bool,
    auth: Value,
    stream: bool,
) -> Task {
    Task::new(move |io| async move {
        let prepared = io
            .wait(|py| {
                py.import("upstream")?
                    .call_method1("_prepare", (&conn, url, options, keyless, auth))
            })
            .await?;
        let (parsed, fields) = Python::attach(|py| prepared.extract::<(Value, Py<PyDict>)>(py))?;
        let result = Python::attach(|py| {
            let client = py.import("upstream")?.call_method1("_client", (conn,))?;
            let action = if stream { "stream" } else { "request" };
            client
                .call_method(action, (method, parsed), Some(fields.bind(py)))
                .map(Bound::unbind)
        })?;
        // Python открывает и закрывает контекст ответа в той же задаче.
        if stream {
            Ok(result)
        } else {
            io.wait(|py| Ok(result.into_bound(py))).await
        }
    })
}

#[pyfunction]
fn upstream_pinned_context<'py>(pem: &Obj<'py>) -> PyResult<Obj<'py>> {
    gateway_pinned_context(pem, pem.py().import("ssl")?.as_any())
}

#[pyfunction]
fn upstream_socket(py: Python<'_>, conn: Value, url: Value, probe: bool) -> PyResult<Task> {
    let app = py.import("upstream")?;
    let hooks = (
        app.getattr("_cleaner_only")?.unbind(),
        app.getattr("_listed")?.unbind(),
        app.getattr("named")?.unbind(),
        app.getattr("_host_header")?.unbind(),
    );
    Ok(gateway_socket(
        conn,
        url,
        probe,
        hooks,
        app.getattr("public_ip")?.unbind(),
    ))
}

#[pyfunction]
#[pyo3(signature=(response,*,body=None))]
fn upstream_message<'py>(
    response: &Obj<'py>,
    body: Option<Obj<'py>>,
) -> PyResult<Option<Obj<'py>>> {
    let body = match body {
        Some(body) => body,
        None => response
            .py()
            .import("upstream")?
            .call_method1("json_body", (response,))?,
    };
    gateway_message(&body)
}

#[pyfunction]
fn upstream_deployment_failure(response: &Obj<'_>) -> PyResult<bool> {
    deployment_failure(
        &response
            .py()
            .import("upstream")?
            .call_method1("json_body", (response,))?,
    )
}

#[pyfunction]
fn upstream_error(response: &Obj<'_>, conn: &Obj<'_>) -> PyResult<String> {
    let app = response.py().import("upstream")?;
    gateway_response_words(
        response,
        conn,
        app.getattr("KEY_PLACE")?.extract()?,
        app.getattr("DEPLOYMENT_DOWN")?.extract()?,
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(upstream_refused_words, m)?)?;
    m.add_function(wrap_pyfunction!(upstream_allowlist, m)?)?;
    m.add_function(wrap_pyfunction!(upstream_entry, m)?)?;
    m.add_function(wrap_pyfunction!(upstream_parse, m)?)?;
    m.add_function(wrap_pyfunction!(upstream_named, m)?)?;
    m.add_function(wrap_pyfunction!(upstream_allowed, m)?)?;
    m.add_function(wrap_pyfunction!(upstream_listed, m)?)?;
    m.add_function(wrap_pyfunction!(upstream_host_header, m)?)?;
    m.add_function(wrap_pyfunction!(upstream_cleaner_only, m)?)?;
    m.add_function(wrap_pyfunction!(upstream_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(upstream_client, m)?)?;
    m.add_function(wrap_pyfunction!(upstream_dispatch, m)?)?;
    m.add_function(wrap_pyfunction!(upstream_pinned_context, m)?)?;
    m.add_function(wrap_pyfunction!(upstream_socket, m)?)?;
    m.add_function(wrap_pyfunction!(upstream_message, m)?)?;
    m.add_function(wrap_pyfunction!(upstream_deployment_failure, m)?)?;
    m.add_function(wrap_pyfunction!(upstream_error, m)?)
}
