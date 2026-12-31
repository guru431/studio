//! Личный и служебный контексты Cleaner. После создания повторно проверяем владельца и снимок настроек.
use crate::async_task::{Io, Task, Value};
use crate::cleaner_context::{cleaner_route_lock, cleaner_route_unlock};
use crate::cleaner_delivery::cleaner_journal_target;
use crate::cleaner_gateway::{cleaner_client_result, cleaner_send_request};
use crate::cleaner_stream::{CleanerEvents, cleaner_personal_finish, cleaner_personal_start};
use crate::source_exchange::cleaner_resolve_route;
use crate::sqlite::Obj;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

fn refused<'py>(app: &Bound<'py, PyModule>, result: PyResult<Obj<'py>>) -> PyResult<Value> {
    let py = app.py();
    match result {
        Err(err) if err.is_instance_of::<PyValueError>(py) => {
            let args = err.value(py).getattr("args")?;
            Err(PyErr::from_value(
                app.call_method1("refused", args.cast::<PyTuple>()?)?,
            ))
        }
        other => other.map(Bound::unbind),
    }
}

#[pyfunction]
fn cleaner_client_request(
    conn: Value,
    method: Value,
    path: String,
    auth: Value,
    missing: bool,
    options: Py<PyDict>,
) -> Task {
    Task::new(move |io| async move {
        Python::attach(|py| {
            py.import("connections")?
                .call_method1("check_reachable", (&conn,))
                .map(drop)
        })?;
        let reply = io
            .wait(|py| {
                let base = conn.bind(py).getattr("base_url")?;
                py.import("upstream")?.call_method(
                    "request",
                    (&conn, method, format!("{base}/api/v1{path}")),
                    Some(options.bind(py)),
                )
            })
            .await;
        Python::attach(|py| {
            let app = py.import("cleaner_client")?;
            let upstream = app.getattr("upstream")?;
            let response = match reply {
                Err(e) if e.matches(py, &upstream.getattr("UpstreamRefused")?)? => {
                    return Err(PyErr::from_value(
                        app.getattr("connections")?
                            .call_method1("refused", (&conn, e.value(py)))?,
                    ));
                }
                Err(e) if e.matches(py, &app.getattr("httpx")?.getattr("HTTPError")?)? => {
                    return Err(PyErr::from_value(app.call_method1(
                        "refused",
                        (
                            "Cleaner недоступен: данные не отправлены облачной модели",
                            502,
                        ),
                    )?));
                }
                other => other?,
            };
            refused(
                &app,
                cleaner_client_result(
                    response.bind(py),
                    conn.bind(py),
                    auth.bind(py),
                    missing,
                    &upstream,
                ),
            )
        })
    })
}

#[pyfunction]
pub(crate) fn cleaner_submit(preview: Value, conn: Value, remote: Value) -> Task {
    Task::new(move |io| async move {
        let answer = io
            .wait(|py| {
                let app = py.import("cleaner_client")?;
                let snapshot = app.getattr("connections")?.getattr("snapshot")?;
                let Some((path, json)) = cleaner_send_request(preview.bind(py), &snapshot)? else {
                    return Err(PyErr::from_value(app.call_method1(
                        "refused",
                        ("Подключение изменилось: проверьте запрос ещё раз",),
                    )?));
                };
                app.call_method("call", (&conn, "POST", path), Some(&obj!(py,"json"=>json)))
            })
            .await?;
        Python::attach(|py| {
            match CleanerEvents::new(conn.bind(py), remote.bind(py), answer.bind(py)) {
                Err(e) if e.is_instance_of::<PyValueError>(py) => Err(PyErr::from_value(
                    py.import("cleaner_client")?
                        .call_method1("refused", (e.value(py).str()?, 502))?,
                )),
                other => Ok(Py::new(py, other?)?.into_any()),
            }
        })
    })
}

async fn personal(io: &Io, key: &Value, conn: &Value) -> PyResult<Value> {
    let (existing, source) = Python::attach(|py| {
        let app = py.import("cleaner_client")?;
        let db = app.getattr("state")?.getattr("DB")?;
        let (existing, source) = cleaner_personal_start(
            &db,
            key.bind(py).extract()?,
            conn.bind(py),
            &app.getattr("connections")?,
            &app.getattr("security")?.getattr("decrypt")?,
        )?;
        Ok::<_, PyErr>((
            existing.map(Bound::unbind),
            source.map(|(snapshot, token)| (snapshot.unbind(), token.unbind())),
        ))
    })?;
    if let Some(existing) = existing {
        return Ok(existing);
    }
    let source = source.expect("new Cleaner context has a snapshot");
    let created = io
        .wait(|py| {
            let options = obj!(py, "json"=>obj!(py,"title"=>"Studio"));
            py.import("cleaner_client")?.call_method(
                "call",
                (conn, "POST", "/chats"),
                Some(&options),
            )
        })
        .await?;
    Python::attach(|py| {
        let app = py.import("cleaner_client")?;
        let db = app.getattr("state")?.getattr("DB")?;
        let handlers = (
            app.getattr("connections")?.getattr("snapshot")?,
            app.getattr("security")?.getattr("encrypt")?,
            app.getattr("clock")?.getattr("NOW")?,
        );
        let source = (source.0.into_bound(py), source.1.into_bound(py));
        let result = cleaner_personal_finish(
            &db,
            key.bind(py).extract()?,
            conn.bind(py),
            created.bind(py),
            source,
            &app.getattr("uuid")?.getattr("uuid4")?,
            handlers,
        );
        refused(&app, result)
    })
}

/// Служебные запросы передаются только на шлюз Cleaner и только с его ключом.
enum Command {
    Check,
    Create(Value),
    Journal { value: String, admin: bool },
}

impl Command {
    fn request<'py>(&self, py: Python<'py>, redact: &mut bool) -> PyResult<Obj<'py>> {
        let app = py.import("cleaner_route")?;
        let header = app.getattr("KEY_HEADER")?;
        let (base, url, headers) = match self {
            Self::Journal { value, admin } => {
                let target = cleaner_journal_target(
                    value,
                    app.getattr("SHARED_MARK")?.extract()?,
                    *admin,
                    &app.getattr("settings")?,
                    &app.getattr("SENT_PATH")?,
                    &header,
                    &app.getattr("_unset")?,
                )?;
                let Some((base, url, headers, hidden)) = target else {
                    let details = obj!(py, "code" => "journal_gone", "message" => app.getattr("JOURNAL_GONE")?);
                    return Err(PyErr::from_value(
                        app.call_method1("HTTPException", (410, details))?,
                    ));
                };
                *redact = hidden;
                (base, url, headers)
            }
            command => {
                let (config, path) = if let Self::Create(config) = command {
                    (config.bind(py).clone(), "CHATS_PATH")
                } else {
                    let config = app
                        .getattr("_replies")?
                        .call_method1("config", (app.call_method0("settings")?, py.None()))?;
                    (config, "CHECK_PATH")
                };
                let base = config.get_item("base_url")?;
                let url = format!("{base}{}", app.getattr(path)?);
                let headers = PyDict::new(py);
                headers.set_item(header, config.get_item("key")?)?;
                (base, url, headers)
            }
        };
        let timeout = if matches!(self, Self::Check) {
            "CHECK_TIMEOUT"
        } else {
            "CONTEXT_TIMEOUT"
        };
        let options =
            obj!(py, "keyless" => true, "headers" => headers, "timeout" => app.getattr(timeout)?);
        let method = if matches!(self, Self::Create(_)) {
            options.set_item("json", obj!(py, "title" => "Studio"))?;
            "POST"
        } else {
            "GET"
        };
        let gateway = app.call_method1("_gateway", (base,))?;
        app.getattr("upstream")?
            .call_method("request", (gateway, method, url), Some(&options))
    }

    async fn send(&self, io: &Io) -> PyResult<Value> {
        let mut redact = false;
        let reply = io.wait(|py| self.request(py, &mut redact)).await;
        Python::attach(|py| {
            let app = py.import("cleaner_route")?;
            let reject = |message: Obj<'_>| {
                let detail = obj!(py, "code"=>"cleaner","message"=>message);
                Ok::<_, PyErr>(PyErr::from_value(
                    app.call_method1("HTTPException", (502, detail))?,
                ))
            };
            let response = match reply {
                Err(e)
                    if e.matches(py, &app.getattr("upstream")?.getattr("UpstreamRefused")?)? =>
                {
                    let message = if matches!(self, Self::Create(_)) {
                        app.getattr("UNLISTED")?
                    } else {
                        "адрес Cleaner убран из списка разрешённых"
                            .into_pyobject(py)?
                            .into_any()
                    };
                    return Err(reject(message)?);
                }
                Err(e) if e.matches(py, &app.getattr("httpx")?.getattr("HTTPError")?)? => {
                    let warning = match self {
                        Self::Create(_) => "cleaner: контекст не создан — Cleaner недоступен",
                        Self::Journal { .. } => "cleaner sent: unreachable",
                        Self::Check => "cleaner check: unreachable",
                    };
                    app.getattr("log")?.call_method1("warning", (warning,))?;
                    let message = if matches!(self, Self::Create(_)) {
                        app.getattr("DOWN")?
                    } else {
                        "Cleaner недоступен".into_pyobject(py)?.into_any()
                    };
                    return Err(reject(message)?);
                }
                other => other?,
            };
            let replies = app.getattr("_replies")?;
            let result = match self {
                Self::Create(_) => {
                    let messages = (
                        app.getattr("KEY_REFUSED")?,
                        app.getattr("ROLE")?,
                        app.getattr("BAD_ID")?,
                    );
                    replies.call_method1("created", (response, app.getattr("words")?, messages))
                }
                Self::Check => replies.call_method1(
                    "check",
                    (response, app.getattr("refusal")?, app.getattr("ROLE")?),
                ),
                Self::Journal { .. } => replies.call_method1(
                    "journal",
                    (
                        response,
                        redact,
                        app.getattr("words")?,
                        app.getattr("JOURNAL_GONE")?,
                    ),
                ),
            };
            result.map(Bound::unbind)
        })
    }
}

async fn routed(io: &Io, key: &Value) -> PyResult<Value> {
    let (config, owner, remote) = Python::attach(|py| {
        let app = py.import("cleaner_route")?;
        let config = app.call_method0("_config")?;
        let db = app.getattr("state")?.getattr("DB")?;
        let (owner, remote) = cleaner_resolve_route(
            &db,
            key.bind(py).extract()?,
            &config,
            &app.getattr("security")?.getattr("decrypt")?,
            &app.getattr("InvalidToken")?,
        )?;
        let Some(owner) = owner else {
            let detail = obj!(py,"code"=>"gone","message"=>app.getattr("CHANGED")?);
            return Err(PyErr::from_value(
                app.call_method1("HTTPException", (404, detail))?,
            ));
        };
        Ok((config.unbind(), owner.unbind(), remote.map(Bound::unbind)))
    })?;
    if let Some(remote) = remote {
        return Ok(remote);
    }
    let command = Command::Create(Python::attach(|py| config.clone_ref(py)));
    let remote = command.send(io).await?;
    Python::attach(|py| {
        let app = py.import("cleaner_route")?;
        let db = app.getattr("state")?.getattr("DB")?;
        let record = (
            py.import("uuid")?.call_method0("uuid4")?.getattr("hex")?,
            remote,
            py.import("clock")?.call_method0("NOW")?,
        );
        let hooks = (
            app.getattr("_owner")?,
            app.getattr("security")?.getattr("encrypt")?,
            app.getattr("CHANGED")?,
        );
        let configs = (config, app.call_method0("settings")?);
        app.getattr("_replies")?
            .call_method1("store", (db, key, owner, record, configs, hooks))
            .map(Bound::unbind)
    })
}

#[pyfunction]
fn cleaner_load_context(locks: Py<PyDict>, key: Value, conn: Option<Value>) -> Task {
    Task::new(move |io| async move {
        let lock = Python::attach(|py| {
            cleaner_route_lock(
                locks.bind(py),
                key.bind(py),
                &py.import("asyncio")?.getattr("Lock")?,
            )
            .map(Bound::unbind)
        })?;
        let result = async {
            io.wait(|py| lock.bind(py).call_method0("acquire")).await?;
            let result = match conn {
                Some(conn) => personal(&io, &key, &conn).await,
                None => routed(&io, &key).await,
            };
            Python::attach(|py| lock.call_method0(py, "release"))?;
            result
        }
        .await;
        Python::attach(|py| cleaner_route_unlock(locks.bind(py), key.bind(py)))?;
        result
    })
}

#[pyfunction]
fn cleaner_check_service() -> Task {
    Task::new(|io| async move { Command::Check.send(&io).await })
}

#[pyfunction]
fn cleaner_sent_request(value: String, admin: bool) -> Task {
    Task::new(move |io| async move { Command::Journal { value, admin }.send(&io).await })
}

#[pyfunction]
fn cleaner_fetch_models(conn: Value) -> Task {
    Task::new(move |io| async move {
        let response = io
            .wait(|py| {
                let app = py.import("cleaner_route")?;
                app.call_method(
                    "request",
                    (&conn, "GET", "/models"),
                    Some(&obj!(py,"timeout"=>app.getattr("CONTEXT_TIMEOUT")?)),
                )
            })
            .await;
        Python::attach(|py| {
            let app = py.import("cleaner_route")?;
            let (status, code, message) = match response {
                Err(e)
                    if e.matches(py, &app.getattr("upstream")?.getattr("UpstreamRefused")?)? =>
                {
                    (
                        409,
                        "refused",
                        app.call_method1("unreachable", (e.value(py), conn))?,
                    )
                }
                Err(e) if e.matches(py, &app.getattr("httpx")?.getattr("HTTPError")?)? => {
                    app.getattr("log")?.call_method1(
                        "warning",
                        (
                            "cleaner models: connection %d unreachable",
                            conn.getattr(py, "id")?,
                        ),
                    )?;
                    let timeout = app.getattr("CONTEXT_TIMEOUT")?.getattr("read")?;
                    (
                        502,
                        "upstream",
                        app.call_method1("down", (e.value(py), timeout))?,
                    )
                }
                Ok(response) => {
                    let items = py.import("connections")?.getattr("model_items")?;
                    return app
                        .getattr("_replies")?
                        .call_method1("models", (response, conn, app.getattr("failure")?, items))
                        .map(Bound::unbind);
                }
                Err(e) => return Err(e),
            };
            let detail = obj!(py,"code"=>code,"message"=>message);
            Err(PyErr::from_value(
                app.call_method1("HTTPException", (status, detail))?,
            ))
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cleaner_client_request, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_submit, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_load_context, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_check_service, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_sent_request, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_fetch_models, m)?)
}
