//! Полный цикл ответа Cleaner: чтение по требованию и остановка незавершённого ответа.
use super::{Io, Reply, Task, Value};
use crate::cleaner_gateway::cleaner_connection;
use crate::cleaner_identity::{cleaner_redeem_ticket, cleaner_token_guard, cleaner_token_result};
use crate::cleaner_stream::CleanerEvents;
use crate::cleaner_tickets::cleaner_ticket_expire;
use crate::integration_flows::{cleaner_submit, forward_cleaner};
use crate::sqlite::Obj;
use pyo3::exceptions::{PyException, PyTimeoutError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
fn stop(_timer: Value, conn: Value, path: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            py.import("cleaner_client")?.call_method(
                "call",
                (conn, "POST", path),
                Some(&obj!(py,"timeout"=>3)),
            )
        })
        .await
    })
}

async fn stop_answer(io: &Io, conn: Value, feed: &Py<CleanerEvents>) -> PyResult<()> {
    let path = Python::attach(|py| feed.getattr(py, "stop_path"))?;
    if Python::attach(|py| path.is_none(py)) {
        return Ok(());
    }
    let stopped = io
        .wait(|py| {
            let timer = py.import("asyncio")?.call_method1("timeout", (3,))?;
            py.import("studio_native")?
                .call_method1("within", (timer, wrap_pyfunction!(stop, py)?, conn, path))
        })
        .await;
    Python::attach(|py| match stopped {
        Err(e)
            if e.is_instance_of::<PyTimeoutError>(py)
                || e.matches(py, &py.import("cleaner_client")?.getattr("HTTPException")?)?
                || e.matches(py, &py.import("httpx")?.getattr("HTTPError")?)?
                || e.matches(py, &py.import("upstream")?.getattr("UpstreamRefused")?)? =>
        {
            Ok(())
        }
        other => other.map(drop),
    })
}

async fn receive(io: &Io, conn: &Value, feed: &Py<CleanerEvents>) -> Reply {
    let (stack, refused) = Python::attach(|py| -> PyResult<_> {
        let stack = py.import("contextlib")?.call_method0("AsyncExitStack")?;
        Ok((
            stack.unbind(),
            py.import("cleaner_client")?.getattr("refused")?.unbind(),
        ))
    })?;
    let response = io
        .wait(|py| {
            let timeout = py.import("httpx")?.call_method(
                "Timeout",
                (1900,),
                Some(&obj!(py,"connect"=>15)),
            )?;
            let url = feed.getattr(py, "url")?;
            let context = py.import("upstream")?.call_method(
                "stream",
                (conn, "GET", url),
                Some(&obj!(py,"timeout"=>timeout)),
            )?;
            stack
                .bind(py)
                .call_method1("enter_async_context", (context,))
        })
        .await?;
    let result = forward_cleaner(io, feed, response, refused).await;
    io.wait(|py| stack.bind(py).call_method0("aclose")).await?;
    result
}

#[pyfunction]
fn cleaner_events(preview: Value) -> Task {
    Task::new(move |io| async move {
        let conn = Python::attach(|py| preview.getattr(py, "conn"))?;
        let feed = io
            .wait(|py| {
                let remote = preview.getattr(py, "remote_id")?;
                let submission = cleaner_submit(preview, conn.clone_ref(py), remote);
                py.import("studio_native")?
                    .call_method1("execute", (submission,))
            })
            .await?;
        let feed =
            Python::attach(|py| -> PyResult<_> { Ok(feed.extract::<Py<CleanerEvents>>(py)?) })?;
        let result = receive(&io, &conn, &feed).await;
        stop_answer(&io, conn, &feed).await?;
        result
    })
}

#[pyfunction]
fn cleaner_translate(
    conn: Value,
    id: Value,
    model: Value,
    system: Value,
    text: Value,
    on_text: Value,
) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let messages = PyList::new(
                    py,
                    [
                        obj!(py, "role"=>"system","content"=>system),
                        obj!(py, "role"=>"user","content"=>text),
                    ],
                )?;
                py.import("cleaner_client")?
                    .call_method1("prepare", (conn, "translate", id, model, messages))
            })
            .await?;
        let (translation, events) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("cleaner_client")?;
            let (preview, shown): (Value, Value) = result.extract(py)?;
            let translation = app.getattr("core")?.call_method1(
                "CleanerTranslation",
                (shown, on_text, app.getattr("refused")?),
            )?;
            let events = app
                .call_method1("events", (preview,))?
                .call_method0("__aiter__")?;
            Ok((translation.unbind(), events.unbind()))
        })?;
        let read = async {
            while let Some(event) = io.next(&events).await? {
                Python::attach(|py| {
                    let event = event.bind(py);
                    translation
                        .call_method1(py, "receive", (event.get_item(0)?, event.get_item(1)?))
                        .map(drop)
                })?;
            }
            Python::attach(|py| translation.getattr(py, "answer"))
        }
        .await;
        io.wait(|py| events.bind(py).call_method0("aclose")).await?;
        read
    })
}

#[pyfunction]
fn cleaner_sweep() -> Task {
    Task::new(move |io| async move {
        loop {
            let purge = io
                .wait(|py| {
                    let app = py.import("cleaner_client")?;
                    cleaner_ticket_expire(
                        app.getattr("TICKETS")?.cast()?,
                        &py.import("clock")?.getattr("NOW")?,
                    )?;
                    app.call_method0("purge")
                })
                .await;
            if let Err(e) = purge {
                Python::attach(|py| {
                    if !e.is_instance_of::<PyException>(py) {
                        return Err(e);
                    }
                    py.import("cleaner_client")?
                        .getattr("log")?
                        .call_method1(
                            "warning",
                            ("Cleaner: сбой уборки (%s)", e.get_type(py).name()?),
                        )
                        .map(drop)
                })?;
            }
            io.wait(|py| py.import("clock")?.call_method1("SLEEP", (60,)))
                .await?;
        }
    })
}

#[pyfunction]
fn cleaner_manual_call(
    uid: Value,
    url: Value,
    key: String,
    method: Value,
    path: String,
    options: Py<PyDict>,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let allowed = py
                .import("upstream")?
                .call_method1("is_allowed", (&url,))?
                .is_truthy()?;
            let conn = cleaner_connection(
                &py.import("connections")?.getattr("Connection")?,
                uid.bind(py),
                url.bind(py),
                allowed,
            )?;
            let prefix = py.import("cleaner_oidc")?.getattr("MANUAL_TOKEN_PREFIX")?;
            let message = key
                .starts_with(prefix.extract::<&str>()?)
                .then_some("Cleaner не подтвердил доступ через Studio");
            let options = options.bind(py);
            options.set_item("auth", format!("Bearer {key}"))?;
            options.set_item("auth_message", message)?;
            options.set_item("preserve_missing", true)?;
            py.import("cleaner_client")?.call_method(
                "call",
                (conn, method, format!("/manual{path}")),
                Some(options),
            )
        })
        .await
    })
}

#[pyfunction]
fn cleaner_token_response(request: Value, cfg: Value, grant: Option<(String, bool)>) -> Task {
    Task::new(move |io| async move {
        let denial = Python::attach(|py| {
            let app = py.import("cleaner_oidc")?;
            let client = app.getattr("CLIENT_ID")?;
            let verify = app.getattr("hmac")?.getattr("compare_digest")?;
            let error = app.getattr("_error")?;
            let headers = request.bind(py).getattr("headers")?;
            cleaner_token_guard(
                cfg.bind(py),
                &headers,
                client.extract()?,
                grant.is_none(),
                &verify,
                &error,
            )
            .map(|r| r.map(Bound::unbind))
        })?;
        if let Some(denied) = denial {
            return Ok(denied);
        }
        let limit = if grant.is_some() { 128 } else { 2048 };
        let body = io
            .wait(|py| {
                py.import("auth")?
                    .call_method1("small_body", (request, limit))
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("cleaner_oidc")?;
            let reply = if let Some((prefix, workspace)) = grant {
                let callbacks = (
                    py.import("clock")?.getattr("NOW")?,
                    app.getattr("_client_binding")?,
                    py.import("security")?.getattr("digest")?,
                    py.import("lock_policy")?.getattr("locked")?,
                    app.getattr("hmac")?.getattr("digest")?,
                );
                cleaner_redeem_ticket(
                    &py.import("state")?.getattr("DB")?,
                    cfg.bind(py),
                    body.bind(py),
                    &prefix,
                    workspace,
                    app.getattr("ACCESS_TOKEN_AGE")?.extract()?,
                    callbacks,
                )?
            } else {
                cleaner_token_result(
                    body.bind(py).extract()?,
                    cfg.bind(py),
                    app.getattr("CLIENT_ID")?.extract()?,
                    &app.getattr("_exchange")?,
                )?
            };
            app.getattr("_issuer")?
                .call_method1("result", reply)
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn cleaner_remember<'py>(preview: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = preview.py();
    let app = py.import("cleaner_client")?;
    let tickets = app.getattr("TICKETS")?;
    let ticket = crate::cleaner_gateway::cleaner_add_ticket(
        tickets.cast()?,
        preview,
        &py.import("clock")?.getattr("NOW")?,
        app.getattr("USER_TICKETS")?.extract()?,
        app.getattr("TICKETS_MAX")?.extract()?,
        &app.getattr("uuid")?.getattr("uuid4")?,
    )?;
    if let Some(ticket) = ticket {
        return Ok(ticket);
    }
    Err(PyErr::from_value(app.call_method1(
        "refused",
        (
            "Слишком много открытых предпросмотров: повторите позже",
            429,
        ),
    )?))
}

#[pyfunction]
fn cleaner_take<'py>(
    ticket: &Obj<'py>,
    conn: &Obj<'py>,
    item: &Obj<'py>,
    model: Obj<'py>,
    messages: Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = ticket.py();
    let app = py.import("cleaner_client")?;
    let tickets = app.getattr("TICKETS")?;
    let now = py.import("clock")?.getattr("NOW")?;
    let snapshot = app.getattr("connections")?.getattr("snapshot")?;
    let preview = crate::cleaner_tickets::cleaner_ticket_take(
        tickets.cast()?,
        ticket,
        conn,
        item,
        (model, messages),
        &now,
        &snapshot,
    )?;
    if let Some(preview) = preview {
        return Ok(preview);
    }
    Err(PyErr::from_value(app.call_method1(
        "refused",
        ("Запрос изменился или предпросмотр истёк: проверьте данные ещё раз",),
    )?))
}

#[pyfunction]
fn cleaner_dialog_connection<'py>(uid: &Obj<'py>, chat: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let row = crate::cleaner_records::cleaner_chat_connection(
        &py.import("state")?.getattr("DB")?,
        chat,
        uid,
    )?;
    if row.is_none() {
        let detail = obj!(py, "code"=>"gone","message"=>"такого диалога нет");
        return Err(PyErr::from_value(
            py.import("cleaner_route")?
                .call_method1("HTTPException", (404, detail))?,
        ));
    }
    row.get_item("connection_id")
}

#[pyfunction]
fn cleaner_require_speech<'py>(
    uid: i64,
    dialog: &Obj<'py>,
    conn: &Obj<'py>,
    routed: bool,
    chat: &Obj<'py>,
) -> PyResult<()> {
    let py = dialog.py();
    let app = py.import("cleaner_route")?;
    let checks = (
        app.getattr("chat_connection")?,
        app.getattr("is_external")?,
        app.getattr("dialog_routed")?,
    );
    if crate::cleaner_records::cleaner_speech_blocked(uid, dialog, conn, routed, chat, checks)? {
        let detail = obj!(py,"code"=>"cleaner_dialog","message"=>app.getattr("DIALOG_SPEECH")?);
        return Err(PyErr::from_value(
            app.call_method1("HTTPException", (409, detail))?,
        ));
    }
    Ok(())
}

#[pyfunction]
fn cleaner_gateway_headers<'py>(
    config: &Obj<'py>,
    conn: &Obj<'py>,
    remote: &Obj<'py>,
    hold: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = config.py();
    let app = py.import("cleaner_route")?;
    let key = app.getattr("KEY_HEADER")?;
    let provider = app.getattr("UPSTREAM_HEADER")?;
    let chat = app.getattr("CHAT_HEADER")?;
    let tools = app.getattr("HOLD_HEADER")?;
    let fields = (
        key.extract()?,
        provider.extract()?,
        chat.extract()?,
        tools.extract()?,
    );
    let token = py.import("connections")?.call_method1("token", (conn,))?;
    let url = py
        .import("httpx")?
        .call_method1("URL", (conn.getattr("base_url")?,))?
        .str()?;
    let maximum = app.getattr("HOLD_MAX")?.extract()?;
    match crate::endpoints::cleaner_headers(
        fields,
        &config.get_item("key")?,
        token.extract()?,
        url.to_str()?,
        remote,
        hold,
        maximum,
    ) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            let detail = obj!(py,"code"=>"hold_tools","message"=>app.getattr("HOLD_WORDS")?);
            Err(PyErr::from_value(
                app.call_method1("HTTPException", (409, detail))?,
            ))
        }
        other => other,
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cleaner_remember, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_take, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_dialog_connection, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_require_speech, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_gateway_headers, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_events, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_translate, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_sweep, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_manual_call, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_token_response, m)?)
}
