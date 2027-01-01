//! HTTP, WebSocket и получение сертификата используют один и тот же проверенный адрес.
use crate::async_task::{Io, Task, Value};
use crate::gateway_settings::gateway_addresses;
use crate::gateway_transport::{
    gateway_certificate_probe, gateway_http_plan, gateway_pin_url, gateway_resolve_target,
    gateway_socket_plan, gateway_ws_target,
};
use crate::provider_limits::provider_model_data;
use crate::provider_runtime::{provider_metadata, provider_metadata_target, provider_model_target};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

async fn pin(io: &Io, conn: &Value, url: Value, public: &Value) -> PyResult<Value> {
    let addresses = io
        .wait(|py| {
            let app = py.import("upstream")?;
            let target = gateway_resolve_target(url.bind(py), &app.getattr("DEFAULT_PORTS")?)?;
            app.call_method1("RESOLVE", target)
        })
        .await?;
    Python::attach(|py| {
        let refused = py.import("upstream")?.getattr("UpstreamRefused")?;
        gateway_pin_url(
            conn.bind(py),
            url.bind(py),
            addresses.bind(py),
            public.bind(py),
            &refused,
        )
        .map(Bound::unbind)
    })
}

#[pyfunction]
pub(crate) fn gateway_prepare(
    conn: Value,
    url: Value,
    options: Py<PyDict>,
    keyless: bool,
    auth: Value,
    hooks: (Value, Value, Value),
    public: Value,
) -> Task {
    Task::new(move |io| async move {
        let (target, named, fields) = Python::attach(|py| {
            let ports = py.import("upstream")?.getattr("DEFAULT_PORTS")?;
            let hooks = (
                hooks.0.into_bound(py),
                hooks.1.into_bound(py),
                hooks.2.into_bound(py),
            );
            let (target, named, fields) = gateway_http_plan(
                conn.bind(py),
                url.bind(py),
                options.bind(py),
                keyless,
                auth.bind(py),
                ports.cast()?,
                hooks,
            )?;
            Ok::<_, PyErr>((target.unbind(), named, fields.unbind()))
        })?;
        let address = if named {
            pin(&io, &conn, target, &public).await?
        } else {
            target
        };
        Python::attach(|py| (address, fields).into_py_any(py))
    })
}

async fn certificate(io: &Io, address: &Value, name: &Value) -> PyResult<Value> {
    let connection = io
        .wait(|py| {
            let app = py.import("upstream")?;
            let runtime = app.getattr("asyncio")?;
            let (host, port, options) =
                gateway_certificate_probe(address.bind(py), name.bind(py), &app.getattr("ssl")?)?;
            let request = runtime.call_method("open_connection", (host, port), Some(&options))?;
            runtime.call_method1("wait_for", (request, app.getattr("CERT_FETCH_SEC")?))
        })
        .await?;
    Python::attach(|py| {
        let writer = connection.bind(py).get_item(1)?;
        let result = writer
            .call_method1("get_extra_info", ("ssl_object",))
            .and_then(|tls| {
                tls.call_method("getpeercert", (), Some(&obj!(py,"binary_form"=>true)))
            });
        writer.call_method0("close")?;
        result.map(Bound::unbind)
    })
}

#[pyfunction]
pub(crate) fn gateway_socket(
    conn: Value,
    url: Value,
    probe: bool,
    hooks: (Value, Value, Value, Value),
    public: Value,
) -> Task {
    Task::new(move |io| async move {
        let (target, name, host) = Python::attach(|py| {
            let hooks = (
                hooks.0.into_bound(py),
                hooks.1.into_bound(py),
                hooks.2.into_bound(py),
                hooks.3.into_bound(py),
            );
            let (target, name, host) =
                gateway_socket_plan(conn.bind(py), url.bind(py), probe, hooks)?;
            Ok::<_, PyErr>((
                target.unbind(),
                name.into_py_any(py)?,
                host.into_py_any(py)?,
            ))
        })?;
        let address = if Python::attach(|py| name.is_truthy(py))? {
            pin(&io, &conn, target, &public).await?
        } else {
            target
        };
        if probe {
            return certificate(&io, &address, &name).await;
        }
        Python::attach(|py| {
            let app = py.import("upstream")?;
            let hooks = (
                app.getattr("pinned_context")?,
                app.getattr("ssl")?.getattr("create_default_context")?,
                app.getattr("WsTarget")?,
            );
            gateway_ws_target(
                conn.bind(py),
                address.bind(py),
                name.bind(py),
                host.bind(py),
                &app.getattr("DEFAULT_PORTS")?,
                hooks,
            )
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn provider_fetch_models(conn: Value, slot: bool) -> Task {
    Task::new(move |io| async move {
        let url = Python::attach(|py| {
            let check = py.import("connections")?.getattr("check_reachable")?;
            provider_model_target(conn.bind(py), slot, &check)
        })?;
        let Some(url) = url else {
            // Выбранный маршрут через Cleaner нельзя заменять прямым запросом при ошибке.
            return io
                .wait(|py| py.import("cleaner_route")?.call_method1("models", (conn,)))
                .await;
        };
        let response = io
            .wait(|py| {
                py.import("upstream")?
                    .call_method1("request", (&conn, "GET", url))
            })
            .await;
        let data = Python::attach(|py| {
            let app = py.import("connections")?;
            let upstream = app.getattr("upstream")?;
            let response = match response {
                Err(e) if e.matches(py, &upstream.getattr("UpstreamRefused")?)? => {
                    return Err(PyErr::from_value(
                        app.call_method1("refused", (&conn, e.value(py)))?,
                    ));
                }
                Err(e) if e.matches(py, &app.getattr("httpx")?.getattr("HTTPError")?)? => {
                    let name = conn.bind(py).getattr("name")?;
                    let detail = obj!(py, "code"=>"upstream","message"=>format!("нет связи с подключением «{name}»"));
                    return Err(PyErr::from_value(
                        app.call_method1("HTTPException", (502, detail))?,
                    ));
                }
                other => other?,
            };
            provider_model_data(
                conn.bind(py),
                response.bind(py),
                &upstream,
                &app.getattr("HTTPException")?,
            )
            .map(Bound::unbind)
        })?;
        if slot {
            Python::attach(|py| {
                py.import("connections")?
                    .call_method1("model_items", (data,))
                    .map(Bound::unbind)
            })
        } else {
            io.wait(|py| {
                py.import("connections")?
                    .call_method1("catalogue_items", (conn, data))
            })
            .await
        }
    })
}

#[pyfunction]
fn provider_read_metadata(
    conn: Value,
    model: Value,
    items: Option<Py<PyList>>,
    timeout: Value,
) -> Task {
    Task::new(move |io| async move {
        let target = Python::attach(|py| {
            provider_metadata_target(
                conn.bind(py),
                items.as_ref().map(|list| list.bind(py).as_any()),
            )
        })?;
        let response = if let Some(url) = target {
            let reply = io
                .wait(|py| {
                    let options = obj!(py,"timeout"=>timeout);
                    py.import("upstream")?.call_method(
                        "request",
                        (conn, "GET", url),
                        Some(&options),
                    )
                })
                .await;
            Python::attach(|py| match reply {
                Err(e)
                    if e.matches(py, &py.import("httpx")?.getattr("HTTPError")?)?
                        || e.matches(py, &py.import("upstream")?.getattr("UpstreamRefused")?)? =>
                {
                    Ok(py.None())
                }
                other => other,
            })?
        } else {
            Python::attach(|py| py.None())
        };
        Python::attach(|py| {
            let read = py.import("upstream")?.getattr("json_body")?;
            let catalogue = py
                .import("connections")?
                .getattr("chat_sampling")?
                .getattr("catalogue")?;
            provider_metadata(
                response.bind(py),
                model.bind(py),
                items.as_ref().map(|list| list.bind(py)),
                &read,
                &catalogue,
            )
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn gateway_resolve(host: Value, port: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let current = py.import("asyncio")?.call_method0("get_running_loop")?;
                let options = obj!(py, "type"=>py.import("socket")?.getattr("SOCK_STREAM")?);
                current.call_method("getaddrinfo", (host, port), Some(&options))
            })
            .await;
        Python::attach(|py| {
            let infos = match result {
                Err(e) if e.is_instance_of::<PyOSError>(py) => {
                    return Err(PyErr::from_value(
                        py.import("httpx")?
                            .call_method1("ConnectError", ("имя не разрешилось",))?,
                    ));
                }
                other => other?,
            };
            Ok(gateway_addresses(infos.bind(py))?.into_any().unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(gateway_resolve, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_socket, m)?)?;
    m.add_function(wrap_pyfunction!(provider_fetch_models, m)?)?;
    m.add_function(wrap_pyfunction!(provider_read_metadata, m)?)
}
