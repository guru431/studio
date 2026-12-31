//! Жизненный цикл сеанса Open WebUI. Проверку TLS, блокировку токена и сокет предоставляет Python.
use crate::async_task::{Io, Task, Value};
use crate::owui_delivery::owui_link_closed;
use crate::owui_link_state::{owui_await_link, owui_reconnect, owui_settled};
use crate::owui_login::owui_refresh_result;
use crate::owui_store::owui_prepare_refresh;
use crate::owui_transport::{
    owui_socket_account, owui_socket_auth, owui_socket_failed, owui_socket_session,
};
use pyo3::exceptions::{PyException, PyTimeoutError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

enum Token {
    Fresh(Value),
    Pending(Value, Value),
}

#[pyfunction]
fn owui_rotate_token(acc: Value, force: bool, stale: Value, uuid: Value) -> Task {
    Task::new(move |io| async move {
        let token = Python::attach(|py| {
            let app = py.import("owui_tokens")?;
            let db = py.import("state")?.getattr("DB")?;
            let actions = (
                app.getattr("_fresh")?,
                app.getattr("load")?,
                app.getattr("save")?,
                uuid.into_bound(py),
            );
            let (token, prepared) = owui_prepare_refresh(
                &db,
                &acc.bind(py).getattr("id")?,
                force,
                stale.bind(py),
                actions,
                &app.getattr("Relogin")?,
            )?;
            match prepared {
                Some((sid, body)) => Ok::<_, PyErr>(Token::Pending(sid.unbind(), body.unbind())),
                None => Ok(Token::Fresh(token.expect("cached token").unbind())),
            }
        })?;
        let (sid, body) = match token {
            Token::Fresh(value) => return Ok(value),
            Token::Pending(sid, body) => (sid, body),
        };
        let response = io
            .wait(|py| {
                let timeout = py.import("owui_tokens")?.getattr("REQUEST_SEC")?;
                let (url, options) = acc
                    .bind(py)
                    .call_method1("refresh", (body, timeout))?
                    .extract::<(Bound<'_, PyAny>, Bound<'_, PyDict>)>()?;
                py.import("upstream")?
                    .call_method("request", (&acc, "POST", url), Some(&options))
            })
            .await;
        Python::attach(|py| {
            let app = py.import("owui_tokens")?;
            let result = match response {
                Err(e) if e.matches(py, &py.import("httpx")?.getattr("HTTPError")?)? => {
                    // Сохраняем цепочку TLS для owui_cert_error, как при raise … from None.
                    let unavailable = app.call_method1("Unavailable", (py.None(),))?;
                    unavailable.setattr("__context__", e.value(py))?;
                    unavailable.setattr("__suppress_context__", true)?;
                    return Err(PyErr::from_value(unavailable));
                }
                other => other?,
            };
            let target = (acc.bind(py).getattr("id")?, sid.into_bound(py));
            let handlers = (
                app.getattr("Secret")?,
                app.getattr("save")?,
                app.getattr("clock")?.getattr("NOW")?,
            );
            let cache = (
                app.getattr("TOKENS")?.cast_into::<PyDict>()?,
                app.getattr("TOKEN_SEC")?.extract()?,
            );
            let errors = (
                app.getattr("relogin")?,
                app.getattr("Unavailable")?,
                app.getattr("Relogin")?,
                app.getattr("log")?,
            );
            owui_refresh_result(
                &py.import("state")?.getattr("DB")?,
                target,
                result.bind(py),
                &py.import("upstream")?.getattr("json_body")?,
                handlers,
                cache,
                errors,
            )
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
pub(crate) fn owui_connect_socket(link: Value, acc: Value) -> Task {
    Task::new(move |io| async move {
        let version = io
            .wait(|py| py.import("owui")?.call_method1("_config", (&acc,)))
            .await?;
        let account = Python::attach(|py| {
            let replace = py
                .import("owui")?
                .getattr("Account")?
                .getattr("with_version")?;
            owui_socket_account(
                &py.import("state")?.getattr("DB")?,
                link.bind(py),
                version.bind(py),
                &replace,
            )
            .map(Bound::unbind)
        })?;
        let check = io
            .wait(|py| {
                let app = py.import("owui")?;
                app.call_method1("call", (&account, "GET", app.getattr("CHECK_PATH")?))
            })
            .await?;
        let token = io
            .wait(|py| {
                let app = py.import("owui_link")?;
                let tokens = app.getattr("owui_tokens")?;
                let offline = (app.getattr("HTTPException")?, app.getattr("OFFLINE")?);
                let code = check.bind(py).getattr("status_code")?.extract()?;
                owui_socket_auth(
                    account.bind(py),
                    code,
                    &tokens.getattr("relogin")?,
                    offline,
                    &app.getattr("log")?,
                )?;
                tokens.call_method1("access", (&account,))
            })
            .await?;
        let target = io
            .wait(|py| {
                let app = py.import("owui_link")?;
                let url = account
                    .bind(py)
                    .getattr("base_url")?
                    .add(app.getattr("SOCKET_PATH")?)?;
                app.getattr("upstream")?
                    .call_method1("ws_target", (&account, url))
            })
            .await?;
        let transport = io
            .wait(|py| {
                let app = py.import("owui_link")?;
                app.call_method1(
                    "CONNECT",
                    (target, obj!(py,"User-Agent"=>app.getattr("USER_AGENT")?)),
                )
            })
            .await?;
        Python::attach(|py| link.bind(py).setattr("transport", transport))?;
        Ok(token)
    })
}

#[pyfunction]
fn owui_wait_link(link: Value, aid: Value) -> Task {
    Task::new(move |io| async move {
        let (sid, settled) = Python::attach(|py| {
            let now = py.import("clock")?.call_method0("NOW")?;
            let (sid, settled) = owui_await_link(link.bind(py), &now)?;
            Ok::<_, PyErr>((sid.map(Bound::unbind), settled.map(Bound::unbind)))
        })?;
        if let Some(sid) = sid {
            return Ok(sid);
        }
        if let Some(settled) = settled {
            let wait = io
                .wait(|py| {
                    let app = py.import("owui_link")?;
                    app.getattr("asyncio")?.call_method1(
                        "wait_for",
                        (
                            settled.bind(py).call_method0("wait")?,
                            app.getattr("CONNECT_WAIT_SEC")?,
                        ),
                    )
                })
                .await;
            if let Err(e) = wait {
                return Python::attach(|py| {
                    if !e.is_instance_of::<PyTimeoutError>(py) {
                        return Err(e);
                    }
                    let app = py.import("owui_link")?;
                    app.getattr("log")?.call_method1(
                        "info",
                        (
                            "owui %d: соединение не поднялось за %d с",
                            aid,
                            app.getattr("CONNECT_WAIT_SEC")?,
                        ),
                    )?;
                    Err(PyErr::from_value(app.call_method1(
                        "HTTPException",
                        (503, app.getattr("OFFLINE")?),
                    )?))
                });
            }
        }
        Python::attach(|py| {
            owui_socket_session(
                link.bind(py),
                &py.import("owui_link")?.getattr("HTTPException")?,
            )
            .map(Bound::unbind)
        })
    })
}

fn idle(py: Python<'_>, link: &Value) -> PyResult<()> {
    let aid = link.bind(py).getattr("acc")?.getattr("id")?;
    py.import("owui_link")?
        .getattr("log")?
        .call_method1("info", ("owui %d: соединение закрыто по простою", aid))?;
    Ok(())
}

async fn run(io: &Io, link: &Value) -> PyResult<()> {
    let mut pause = 0;
    loop {
        Python::attach(|py| {
            let link = link.bind(py);
            link.setattr("state", "connecting")?;
            link.getattr("wake")?.call_method0("clear").map(|_| ())
        })?;
        let result = async {
            io.wait(|py| link.bind(py).call_method0("_open")).await?;
            pause = 0;
            let response = io.wait(|py| link.bind(py).call_method0("_pump")).await?;
            Python::attach(|py| response.is_truthy(py))
        }
        .await;
        let retry = Python::attach(|py| match result {
            Ok(true) => {
                idle(py, link)?;
                Ok(false)
            }
            Ok(false) => Ok(true),
            Err(e) if e.is_instance_of::<PyException>(py) => {
                let app = py.import("owui_link")?;
                let classes = (
                    app.getattr("HTTPException")?,
                    app.getattr("owui_tokens")?.getattr("Relogin")?,
                );
                let issues = (app.getattr("RELOGIN")?, app.getattr("OFFLINE")?);
                owui_socket_failed(
                    link.bind(py),
                    e.value(py).as_any(),
                    classes,
                    issues,
                    &app.getattr("CLOSED_WATCH")?,
                    &app.getattr("log")?,
                )
            }
            Err(e) => Err(e),
        });
        // Сбрасываем sid и будим ожидающих также при остановке сессии или отмене.
        io.wait(|py| {
            link.bind(py).setattr("sid", py.None())?;
            link.bind(py).call_method0("_close_transport")
        })
        .await?;
        Python::attach(|py| owui_settled(link.bind(py), &py.import("asyncio")?.getattr("Event")?))?;
        if !retry? {
            return Ok(());
        }
        let reconnect = Python::attach(|py| {
            let max = py
                .import("owui_link")?
                .getattr("RECONNECT_MAX_SEC")?
                .extract()?;
            owui_reconnect(link.bind(py), pause, max)
        })?;
        let Some((delay, wait)) = reconnect else {
            return Python::attach(|py| idle(py, link));
        };
        pause = delay;
        if wait {
            io.wait(|py| link.bind(py).call_method1("_pause", (delay,)))
                .await?;
        }
    }
}

#[pyfunction]
fn owui_run_link(link: Value) -> Task {
    Task::new(move |io| async move {
        let result = run(&io, &link).await;
        Python::attach(|py| {
            let links = py.import("owui_link")?.getattr("LINKS")?;
            owui_link_closed(links.cast()?, link.bind(py))?;
            result.map(|()| py.None())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owui_rotate_token, m)?)?;
    m.add_function(wrap_pyfunction!(owui_connect_socket, m)?)?;
    m.add_function(wrap_pyfunction!(owui_wait_link, m)?)?;
    m.add_function(wrap_pyfunction!(owui_run_link, m)?)
}
