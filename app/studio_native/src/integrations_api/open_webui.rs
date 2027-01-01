//! Запросы до и после входа в Open WebUI. Только создание сессии получает
//! короткий JWT входа. Для ресурсов используем обычный транспорт с обновлением.
use super::{Obj, Task, Value};
use crate::dialog_links::dialog_revoke_link;
use crate::digests::sha256_bytes;
use crate::owui_accounts::{owui_load_secret, owui_require_login};
use crate::owui_delivery::owui_listen;
use crate::owui_link_state::{owui_detach_link, owui_replace_link};
use crate::owui_socket::owui_cached_token;
use crate::owui_store::owui_session_token;
use pyo3::exceptions::{PyOSError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::fmt::Write;

#[pyfunction]
fn owui_cert_digest(der: &Obj<'_>) -> PyResult<String> {
    let mut out = String::with_capacity(95);
    for byte in sha256_bytes(der)?.as_bytes() {
        if !out.is_empty() {
            out.push(':');
        }
        write!(out, "{byte:02X}").unwrap();
    }
    Ok(out)
}

#[pyfunction]
fn owui_transport_failure(acc: Value, error: Value) -> Task {
    Task::new(move |io| async move {
        let offline = Python::attach(|py| -> PyResult<_> {
            let app = py.import("owui")?;
            let tokens = py.import("owui_tokens")?;
            let upstream = py.import("upstream")?;
            let exc = error.bind(py);
            if exc.is_instance(&tokens.getattr("Relogin")?)? {
                return Ok(Some(
                    app.call_method1("HTTPException", (409, app.getattr("RELOGIN")?))?
                        .unbind(),
                ));
            }
            if exc.is_instance(&upstream.getattr("UpstreamRefused")?)? {
                let words = upstream.call_method1("refused_words", (exc, &acc))?;
                let detail = obj!(py, "code"=>"unlisted", "message"=>words);
                return Ok(Some(
                    app.call_method1("HTTPException", (422, detail))?.unbind(),
                ));
            }
            if !exc.is_instance_of::<PyOSError>()
                && !exc.is_instance(&tokens.getattr("Unavailable")?)?
                && !exc.is_instance(&py.import("httpx")?.getattr("HTTPError")?)?
            {
                return Ok(Some(py.None()));
            }
            Ok(None)
        })?;
        if let Some(result) = offline {
            return Ok(result);
        }
        if Python::attach(|py| {
            py.import("owui")?
                .call_method1("_untrusted", (&error,))?
                .is_truthy()
        })? {
            // Отпечаток здесь намеренно не передаётся. Новый сертификат может принять лишь владелец.
            io.wait(|py| {
                py.import("owui")?
                    .call_method1("_confirm", (&acc, py.None(), acc.getattr(py, "cert_pem")?))
            })
            .await?;
        }
        Python::attach(|py| {
            let app = py.import("owui")?;
            app.getattr("log")?.call_method1(
                "info",
                (
                    "owui %s: Open WebUI недоступен (%s)",
                    acc.getattr(py, "id")?,
                    error.bind(py).get_type().name()?,
                ),
            )?;
            app.call_method1("HTTPException", (503, app.getattr("OFFLINE")?))
                .map(Bound::unbind)
        })
    })
}

enum Login {
    Config,
    SignIn(Value, Value),
    Session(String),
}

fn login(acc: Value, step: Login) -> Task {
    Task::new(move |io| async move {
        let response = io
            .wait(|py| {
                let app = py.import("owui")?;
                let options = obj!(py, "timeout"=>app.getattr("TIMEOUT_SEC")?);
                let (method, path) = match &step {
                    Login::Config => {
                        options.set_item("keyless", true)?;
                        ("GET", "/api/config")
                    }
                    Login::SignIn(email, password) => {
                        options.set_item("keyless", true)?;
                        options.set_item("json", obj!(py, "email"=>email, "password"=>password))?;
                        ("POST", "/api/v1/auths/signin")
                    }
                    Login::Session(token) => {
                        options.set_item("auth", format!("Bearer {token}"))?;
                        options.set_item("json", obj!(py, "name"=>app.getattr("SESSION_NAME")?))?;
                        ("POST", "/api/v1/auths/sessions")
                    }
                };
                let url = format!("{}{path}", acc.bind(py).getattr("base_url")?);
                py.import("upstream")?
                    .call_method("request", (&acc, method, url), Some(&options))
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("owui")?;
            let replies = app.getattr("_replies")?;
            let read = py.import("upstream")?.getattr("json_body")?;
            match step {
                Login::Config => replies.call_method1(
                    "version",
                    (acc, response, read, app.getattr("MIN_VERSION")?),
                ),
                Login::SignIn(_, _) => {
                    let words = (
                        app.getattr("LOGIN")?,
                        app.getattr("PENDING")?,
                        app.getattr("MFA")?,
                    );
                    replies.call_method1(
                        "signin",
                        (acc, response, app.getattr("_refused")?, read, words),
                    )
                }
                Login::Session(_) => replies.call_method1("session", (acc, response, read)),
            }
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn owui_server_version(acc: Value) -> Task {
    login(acc, Login::Config)
}

#[pyfunction]
fn owui_login_password(acc: Value, email: Value, password: Value) -> Task {
    login(acc, Login::SignIn(email, password))
}

#[pyfunction]
fn owui_login_session(acc: Value, token: String) -> Task {
    login(acc, Login::Session(token))
}

#[pyfunction]
fn owui_force_login<'py>(aid: &Obj<'py>, why: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = aid.py();
    let app = py.import("owui_tokens")?;
    owui_require_login(
        &py.import("state")?.getattr("DB")?,
        aid,
        app.getattr("TOKENS")?.cast()?,
    )?;
    app.getattr("log")?
        .call_method1("warning", ("owui %s: %s, нужен вход заново", aid, why))?;
    app.call_method0("Relogin")
}

#[pyfunction]
fn owui_read_secret<'py>(aid: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = aid.py();
    let app = py.import("owui_tokens")?;
    match owui_load_secret(
        &py.import("state")?.getattr("DB")?,
        aid.extract()?,
        &py.import("security")?.getattr("decrypt")?,
        &app.getattr("Secret")?,
    ) {
        Err(err)
            if err.is_instance_of::<PyTypeError>(py)
                || err.is_instance_of::<PyValueError>(py)
                || err.matches(py, &app.getattr("InvalidToken")?)? =>
        {
            Err(PyErr::from_value(app.call_method1(
                "relogin",
                (aid, "сессия не расшифровалась"),
            )?))
        }
        other => other,
    }
}

#[pyfunction]
#[pyo3(signature=(aid, force=false, stale=None))]
fn owui_recent_token<'py>(
    aid: &Obj<'py>,
    force: bool,
    stale: Option<Obj<'py>>,
) -> PyResult<Option<Obj<'py>>> {
    let py = aid.py();
    let app = py.import("owui_tokens")?;
    owui_cached_token(
        &app.getattr("TOKENS")?.call_method1("get", (aid,))?,
        &py.import("clock")?.getattr("NOW")?,
        app.getattr("REFRESH_AHEAD_SEC")?.extract()?,
        force,
        &stale.unwrap_or_else(|| py.None().into_bound(py)),
    )
}

#[pyfunction]
fn owui_access_token(acc: Value) -> Task {
    Task::new(move |io| async move {
        let cached = Python::attach(|py| -> PyResult<_> {
            let app = py.import("owui_tokens")?;
            let token = owui_session_token(
                acc.bind(py),
                &app.getattr("_fresh")?,
                &app.getattr("Relogin")?,
            )?;
            Ok(token.is_truthy()?.then(|| token.unbind()))
        })?;
        if let Some(token) = cached {
            return Ok(token);
        }
        io.wait(|py| py.import("owui_tokens")?.call_method1("renew", (acc,)))
            .await
    })
}

fn checked_id(value: &Obj<'_>, missing: &str) -> PyResult<String> {
    let app = value.py().import("owui")?;
    app.call_method1("_owui_id", (value, app.getattr(missing)?))?
        .extract()
}

enum Chat {
    Read,
    Title(Value),
    Stop,
    Files(Value),
}

fn chat_action(acc: Value, chat: Value, action: Chat) -> Task {
    Task::new(move |io| async move {
        let response = io
            .wait(|py| {
                let app = py.import("owui")?;
                let id = checked_id(chat.bind(py), "NO_CHAT")?;
                let call = app.getattr("call")?;
                if matches!(action, Chat::Stop) {
                    return call.call1((&acc, "POST", format!("/api/tasks/chat/{id}/stop")));
                }
                let path = format!("/api/v1/chats/{id}");
                if let Chat::Title(body) = &action {
                    let title = app.getattr("_replies")?.call_method1(
                        "title",
                        (body.getattr(py, "title")?, app.getattr("EMPTY")?),
                    )?;
                    call.call((&acc, "POST", path), Some(&obj!(py, "json"=>title)))
                } else {
                    call.call1((&acc, "GET", path))
                }
            })
            .await?;
        Python::attach(|py| {
            let replies = py.import("owui")?.getattr("_replies")?;
            match action {
                Chat::Read => replies.call_method1("chat", (acc, response)),
                Chat::Title(_) => replies.call_method1("renamed", (acc, response)),
                Chat::Stop => replies.call_method1("stopped", (acc, response)),
                Chat::Files(parent) => {
                    replies.call_method1("previous_files", (acc, response, parent))
                }
            }
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn owui_read_chat(acc: Value, chat: Value) -> Task {
    chat_action(acc, chat, Chat::Read)
}

#[pyfunction]
fn owui_change_title(acc: Value, chat: Value, body: Value) -> Task {
    chat_action(acc, chat, Chat::Title(body))
}

#[pyfunction]
fn owui_stop_answer(acc: Value, chat: Value) -> Task {
    chat_action(acc, chat, Chat::Stop)
}

#[pyfunction]
fn owui_previous_files(acc: Value, chat: Option<Value>, parent: Option<Value>) -> Task {
    match (chat, parent) {
        (Some(chat), Some(parent)) => chat_action(acc, chat, Chat::Files(parent)),
        _ => {
            Task::new(|_| async { Ok(Python::attach(|py| PyList::empty(py).into_any().unbind())) })
        }
    }
}

#[pyfunction]
fn owui_read_attachment(acc: Value, file_id: Value) -> Task {
    Task::new(move |io| async move {
        let response = io
            .wait(|py| {
                let id = checked_id(file_id.bind(py), "NO_FILE")?;
                py.import("owui")?
                    .call_method1("call", (&acc, "GET", format!("/api/v1/files/{id}")))
            })
            .await?;
        Python::attach(|py| {
            py.import("owui")?
                .getattr("_replies")?
                .call_method1("attachment", (acc, response, file_id))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn owui_remove_file(acc: Value, file_id: Value, draft: bool) -> Task {
    Task::new(move |io| async move {
        let response = io
            .wait(|py| {
                let app = py.import("owui")?;
                let owner = draft
                    .then(|| -> PyResult<_> {
                        Ok((py.import("state")?.getattr("DB")?, acc.getattr(py, "id")?))
                    })
                    .transpose()?;
                let path = app
                    .getattr("_replies")?
                    .call_method1("delete_path", (file_id, owner))?;
                app.call_method1("call", (&acc, "DELETE", path))
            })
            .await?;
        Python::attach(|py| {
            py.import("owui")?
                .getattr("_replies")?
                .call_method1("deleted_file", (acc, response))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn owui_cleanup_upload(acc: Value, file_id: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                py.import("owui")?
                    .call_method1("_delete_remote_file", (&acc, file_id))
            })
            .await;
        Python::attach(|py| {
            if let Err(error) = result {
                let app = py.import("owui")?;
                if !error.matches(py, &app.getattr("HTTPException")?)? {
                    return Err(error);
                }
                app.getattr("log")?.call_method1(
                    "info",
                    (
                        "owui %d: не удалось убрать незавершённую загрузку (код %d)",
                        acc.getattr(py, "id")?,
                        error.value(py).getattr("status_code")?,
                    ),
                )?;
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn owui_require_delivery(py: Python<'_>) -> PyResult<()> {
    if py
        .import("cleaner_route")?
        .call_method0("forced")?
        .is_truthy()?
    {
        let issue = obj!(py, "code"=>"cleaner_forced", "message"=>"Отправка в Open WebUI отключена при обязательном Cleaner");
        return Err(PyErr::from_value(
            py.import("owui")?
                .call_method1("HTTPException", (409, issue))?,
        ));
    }
    Ok(())
}

#[pyfunction]
fn owui_attach_queue<'py>(acc: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = acc.py();
    let app = py.import("owui_link")?;
    let link = app.call_method1("_link", (acc,))?;
    let queue = py
        .import("asyncio")?
        .call_method1("Queue", (app.getattr("WATCH_MAX")?,))?;
    owui_listen(&link, &queue)?;
    Ok(queue)
}

#[pyfunction]
fn owui_change_link(target: Value, restart: bool) -> Task {
    Task::new(move |io| async move {
        let old = Python::attach(|py| -> PyResult<_> {
            let app = py.import("owui_link")?;
            let links = app.getattr("LINKS")?;
            let previous = if restart {
                owui_replace_link(links.cast()?, target.bind(py), &app.getattr("Link")?)?
            } else {
                let waiting = app.getattr("WAITING")?;
                let detached = owui_detach_link(links.cast()?, waiting.cast()?, target.bind(py))?;
                (!detached.is_none()).then_some(detached)
            };
            Ok(previous.map(Bound::unbind))
        })?;
        match old {
            Some(link) => io.wait(|py| link.bind(py).call_method0("close")).await,
            None => Ok(Python::attach(|py| py.None())),
        }
    })
}

#[pyfunction]
fn owui_share_status<'py>(
    request: &Obj<'py>,
    aid: i64,
    chat: &Obj<'py>,
    revoke: bool,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    let shares = py.import("chat_shares")?;
    let source = py
        .import("owui_share")?
        .call_method1("_source", (request, aid, chat))?
        .get_item(1)?;
    let row = shares.call_method("_owned", (request,), Some(source.cast()?))?;
    if !revoke {
        return shares.call_method1("_out", (row, request));
    }
    if row.is_truthy()? {
        dialog_revoke_link(&py.import("state")?.getattr("DB")?, &row.get_item("id")?)?;
        shares.call_method1("_journal", (request, "share_revoke", source))?;
    }
    Ok(py.None().into_bound(py))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owui_cert_digest, m)?)?;
    m.add_function(wrap_pyfunction!(owui_transport_failure, m)?)?;
    m.add_function(wrap_pyfunction!(owui_server_version, m)?)?;
    m.add_function(wrap_pyfunction!(owui_login_password, m)?)?;
    m.add_function(wrap_pyfunction!(owui_login_session, m)?)?;
    m.add_function(wrap_pyfunction!(owui_force_login, m)?)?;
    m.add_function(wrap_pyfunction!(owui_read_secret, m)?)?;
    m.add_function(wrap_pyfunction!(owui_recent_token, m)?)?;
    m.add_function(wrap_pyfunction!(owui_access_token, m)?)?;
    m.add_function(wrap_pyfunction!(owui_read_chat, m)?)?;
    m.add_function(wrap_pyfunction!(owui_change_title, m)?)?;
    m.add_function(wrap_pyfunction!(owui_stop_answer, m)?)?;
    m.add_function(wrap_pyfunction!(owui_previous_files, m)?)?;
    m.add_function(wrap_pyfunction!(owui_read_attachment, m)?)?;
    m.add_function(wrap_pyfunction!(owui_remove_file, m)?)?;
    m.add_function(wrap_pyfunction!(owui_cleanup_upload, m)?)?;
    m.add_function(wrap_pyfunction!(owui_require_delivery, m)?)?;
    m.add_function(wrap_pyfunction!(owui_attach_queue, m)?)?;
    m.add_function(wrap_pyfunction!(owui_change_link, m)?)?;
    m.add_function(wrap_pyfunction!(owui_share_status, m)?)
}
