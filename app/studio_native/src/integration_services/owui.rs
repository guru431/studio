//! Запросы к Open WebUI. Сверка сертификата не меняет доверие без подтверждения.
//! Идентификаторы проверяются до подстановки в маршрут, в журнал идут только коды.
use super::{Task, Value};
use crate::integration_flows::owui_stream_file;
use crate::owui_accounts::owui_forget_draft;
use crate::owui_flow::owui_snapshot;
use crate::owui_requests::owui_tree_view;
use pyo3::exceptions::{PyException, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
fn owui_fetch_certificate(account: Value, digest: Value, pinned: Value) -> Task {
    Task::new(move |io| async move {
        let der = io
            .wait(|py| {
                let url = account.getattr(py, "base_url")?;
                py.import("upstream")?
                    .call_method1("fetch_certificate", (&account, url))
            })
            .await;
        Python::attach(|py| {
            let app = py.import("owui")?;
            let upstream = py.import("upstream")?;
            let data = match der {
                Err(e) if e.matches(py, &upstream.getattr("UpstreamRefused")?)? => {
                    let words = upstream.call_method1("refused_words", (e.value(py), &account))?;
                    let detail = obj!(py, "code"=>"unlisted", "message"=>words);
                    return Err(PyErr::from_value(
                        app.call_method1("HTTPException", (422, detail))?,
                    ));
                }
                Err(e) if e.is_instance_of::<PyOSError>(py) => {
                    return Err(PyErr::from_value(
                        app.call_method1("HTTPException", (503, app.getattr("OFFLINE")?))?,
                    ));
                }
                other => other?,
            };
            let read = (app.getattr("ssl")?, app.getattr("_certificate_info")?);
            let words = (app.getattr("CERT_WORDS")?, app.getattr("PINNED_BROKEN")?);
            app.getattr("_replies")?
                .call_method1(
                    "certificate",
                    (account, data, (pinned, digest), read, words),
                )
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn config(_errors: Value, account: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| py.import("owui")?.call_method1("_config", (account,)))
            .await
    })
}

#[pyfunction]
fn owui_configure(account: Value, digest: Value) -> Task {
    Task::new(move |io| async move {
        let mut account = account;
        let version = match io
            .wait(|py| py.import("owui")?.call_method1("_config", (&account,)))
            .await
        {
            Ok(value) => value,
            Err(error) => {
                let verify = Python::attach(|py| -> PyResult<bool> {
                    Ok(
                        error.matches(py, &py.import("httpx")?.getattr("HTTPError")?)?
                            && py
                                .import("owui")?
                                .call_method1("_untrusted", (error.value(py),))?
                                .is_truthy()?
                            && !account.bind(py).getattr("cert_pem")?.is_truthy()?,
                    )
                })?;
                if !verify {
                    return Err(error);
                }
                let pem = io
                    .wait(|py| {
                        py.import("owui")?
                            .call_method1("_confirm", (&account, digest))
                    })
                    .await?;
                account =
                    Python::attach(|py| account.call_method1(py, "with_certificate", (pem,)))?;
                io.wait(|py| {
                    let errors = py.import("owui")?.call_method1("_errors", (&account,))?;
                    py.import("studio_native")?
                        .call_method1("within", (errors, wrap_pyfunction!(config, py)?, &account))
                })
                .await?
            }
        };
        Python::attach(|py| account.call_method1(py, "with_version", (version,)))
    })
}

#[pyfunction]
fn owui_end_session(account: Value, issued: Option<(Value, Value)>) -> Task {
    Task::new(move |io| async move {
        let issued_only = issued.is_some();
        let reply = if let Some((id, token)) = issued {
            let target = Python::attach(|py| {
                let limit = py.import("owui")?.getattr("REVOKE_SEC")?;
                account
                    .bind(py)
                    .call_method1("revoke", (id, token, limit))?
                    .extract::<Option<(Value, Py<PyDict>)>>()
            })?;
            let Some((url, options)) = target else {
                return Ok(Python::attach(|py| py.None()));
            };
            io.wait(|py| {
                py.import("upstream")?.call_method(
                    "request",
                    (&account, "DELETE", url),
                    Some(options.bind(py)),
                )
            })
            .await
        } else {
            io.wait(|py| {
                let app = py.import("owui")?;
                let session = py
                    .import("owui_tokens")?
                    .call_method1("load", (account.getattr(py, "id")?,))?
                    .getattr("session_id")?;
                let id = app.call_method1("_owui_id", (session, app.getattr("NO_CHAT")?))?;
                let timeout = app.getattr("REVOKE_SEC")?;
                let path = format!("/api/v1/auths/sessions/{}", id.extract::<&str>()?);
                let call = app.call_method(
                    "call",
                    (&account, "DELETE", path),
                    Some(&obj!(py, "timeout"=>&timeout)),
                )?;
                py.import("asyncio")?
                    .call_method1("wait_for", (call, timeout))
            })
            .await
        };
        Python::attach(|py| {
            let app = py.import("owui")?;
            let log = app.getattr("log")?;
            let id = account.getattr(py, "id")?;
            match reply {
                Ok(response) => {
                    log.call_method1(
                        "info",
                        (
                            "owui %d: отзыв сессии — код %d",
                            id,
                            response.getattr(py, "status_code")?,
                        ),
                    )?;
                }
                Err(e) => {
                    if !e.is_instance_of::<PyException>(py)
                        || (issued_only
                            && !e.matches(py, &py.import("httpx")?.getattr("HTTPError")?)?
                            && !e
                                .matches(py, &py.import("upstream")?.getattr("UpstreamRefused")?)?)
                    {
                        return Err(e);
                    }
                    let mut code = e.get_type(py).name()?.into_any();
                    if !issued_only && e.matches(py, &app.getattr("HTTPException")?)? {
                        let detail = e.value(py).getattr("detail")?;
                        if let Ok(detail) = detail.cast::<PyDict>() {
                            if let Some(value) = detail.get_item("code")? {
                                if value.is_truthy()? {
                                    code = value;
                                }
                            }
                        }
                    }
                    log.call_method1("info", ("owui %d: сессия не отозвана (%s)", id, code))?;
                }
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn owui_tree(account: Value) -> Task {
    Task::new(move |io| async move {
        let replies = io
            .wait(|py| {
                let get = py.import("owui")?.getattr("call")?;
                let pinned = get.call1((&account, "GET", "/api/v1/chats/pinned"))?;
                let folders = get.call1((&account, "GET", "/api/v1/folders/"))?;
                let page = obj!(py, "params"=>obj!(py, "page"=>1));
                let chats = get.call((&account, "GET", "/api/v1/chats/"), Some(&page))?;
                py.import("asyncio")?
                    .call_method1("gather", (pinned, folders, chats))
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("owui")?;
            let rows = replies.bind(py);
            let tree = owui_tree_view(
                account.bind(py),
                &rows.get_item(0)?,
                &rows.get_item(1)?,
                &rows.get_item(2)?,
                &app.getattr("_chats")?,
                &app.getattr("_replies")?.getattr("folders")?,
            )?;
            Ok(tree.into_any().unbind())
        })
    })
}

#[pyfunction]
fn owui_list_chats(account: Value, page: Value, text: Value) -> Task {
    Task::new(move |io| async move {
        let query = Python::attach(|py| -> PyResult<_> {
            if text.is_none(py) {
                return Ok(Some(("/api/v1/chats/", obj!(py, "page"=>page).unbind())));
            }
            let search = text.bind(py).call_method0("strip")?;
            if !search.is_truthy()? {
                return Ok(None);
            }
            Ok(Some((
                "/api/v1/chats/search",
                obj!(py, "text"=>search).unbind(),
            )))
        })?;
        let Some((path, params)) = query else {
            return Python::attach(|py| {
                Ok(obj!(py, "chats"=>PyList::empty(py)).into_any().unbind())
            });
        };
        let response = io
            .wait(|py| {
                py.import("owui")?.call_method(
                    "call",
                    (&account, "GET", path),
                    Some(&obj!(py,"params"=>params)),
                )
            })
            .await?;
        Python::attach(|py| {
            let chats = py
                .import("owui")?
                .call_method1("_chats", (account, response))?;
            Ok(obj!(py, "chats"=>chats).into_any().unbind())
        })
    })
}

#[pyfunction]
fn owui_chat_activity(account: Value, chat: String) -> Task {
    Task::new(move |io| async move {
        let view = io
            .wait(|py| {
                py.import("owui")?
                    .call_method1("read_chat", (&account, &chat))
            })
            .await?;
        let tasks = io
            .wait(|py| {
                py.import("owui")?
                    .call_method1("call", (account, "GET", format!("/api/tasks/chat/{chat}")))
            })
            .await?;
        Python::attach(|py| {
            let read = py.import("upstream")?.getattr("json_body")?;
            py.import("owui")?
                .getattr("_replies")?
                .call_method1("activity", (view, tasks, read))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn owui_remove_chat(account: Value, chat: String, request: Value) -> Task {
    Task::new(move |io| async move {
        let response = io
            .wait(|py| {
                py.import("auth")?.call_method1("recheck", (request,))?;
                py.import("owui")?.call_method1(
                    "call",
                    (&account, "DELETE", format!("/api/v1/chats/{chat}")),
                )
            })
            .await?;
        Python::attach(|py| {
            let db = py.import("state")?.getattr("DB")?;
            let forget = py.import("owui_link")?.getattr("forget_chat")?;
            let kind = py.import("chat_shares")?.getattr("OWUI")?;
            py.import("owui")?
                .getattr("_replies")?
                .call_method1("deleted_chat", (db, account, chat, response, forget, kind))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn owui_relay(account: Value, fid: String, request: Value, stack: Value) -> Task {
    Task::new(move |io| async move {
        let response = io
            .wait(|py| {
                py.import("owui")?.call_method1(
                    "_open",
                    (&account, format!("/api/v1/files/{fid}/content"), &stack),
                )
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("owui")?;
            let info = app
                .getattr("_replies")?
                .call_method1("file", (&account, &response))?;
            let options = obj!(py, "media_type"=>info.get_item(0)?, "headers"=>info.get_item(1)?);
            let chunk = py.import("media")?.getattr("CHUNK")?.extract()?;
            let blocks = owui_stream_file(response, account, request, chunk);
            let stream = py
                .import("studio_native")?
                .call_method1("stream", (blocks,))?;
            app.call_method(
                "_Relay",
                (stack.call_method0(py, "pop_all")?, stream),
                Some(&options),
            )
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn owui_remove_draft(account: Value, aid: Value, fid: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            py.import("auth")?.call_method1("recheck", (request,))?;
            py.import("owui")?.call_method(
                "_delete_remote_file",
                (account, &fid),
                Some(&obj!(py,"draft"=>true)),
            )
        })
        .await?;
        Python::attach(|py| {
            owui_forget_draft(
                &py.import("state")?.getattr("DB")?,
                aid.bind(py),
                fid.bind(py),
            )?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn owui_snapshot_chat(account: Value, chat: Value) -> Task {
    Task::new(move |io| async move {
        let view = io
            .wait(|py| {
                py.import("owui")?
                    .call_method1("read_chat", (account, chat))
            })
            .await?;
        Python::attach(|py| {
            let snapshot = owui_snapshot(view.bind(py))?;
            py.import("chat_shares")?
                .call_method1("_encode", (&snapshot,))?;
            Ok(snapshot.into_any().unbind())
        })
    })
}

#[pyfunction]
fn owui_share_chat(
    account: Value,
    chat: Value,
    source: Py<PyDict>,
    request: Value,
    body: Value,
    refresh: bool,
) -> Task {
    Task::new(move |io| async move {
        let expected = Python::attach(|py| {
            let shares = py.import("chat_shares")?;
            let current = shares.call_method("_owned", (&request,), Some(source.bind(py)))?;
            if refresh && !current.is_truthy()? {
                shares.call_method0("_gone").map(Bound::unbind)
            } else {
                Ok(current.unbind())
            }
        })?;
        let snapshot = io
            .wait(|py| {
                py.import("owui_share")?
                    .call_method1("snapshot", (account, chat))
            })
            .await?;
        io.wait(|py| {
            let options = source.bind(py).copy()?;
            if refresh {
                options.set_item("refresh", true)?;
            }
            py.import("chat_shares")?.call_method(
                "_store",
                (request, body, snapshot, expected),
                Some(&options),
            )
        })
        .await
    })
}

fn request_account<'py>(py: Python<'py>, request: &Value, aid: i64) -> PyResult<Bound<'py, PyAny>> {
    let uid = request
        .bind(py)
        .getattr("state")?
        .getattr("user")?
        .getattr("id")?;
    py.import("owui")?.call_method1("load", (uid, aid))
}

// Операция создаётся без запуска. Проверка сессии и запрос к серверу
// начинаются внутри блокировки чата или набора черновиков.
fn locked<'py>(lock: &Bound<'py, PyAny>, operation: Task) -> PyResult<Bound<'py, PyAny>> {
    let adapter = lock.py().import("studio_native")?;
    adapter.call_method1("scoped", (lock, adapter.getattr("execute")?, operation))
}

#[pyfunction]
fn owui_manage_chat(request: Value, aid: i64, chat: Value, pinned: Option<bool>) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let m = py.import("owui")?;
            let account = request_account(py, &request, aid)?.unbind();
            let id = m.call_method1("_owui_id", (chat, m.getattr("NO_CHAT")?))?;
            let lock = m.call_method1("chat_lock", (aid, &id))?;
            let operation = if let Some(flag) = pinned {
                crate::integration_flows::owui_set_pin(
                    account,
                    id.extract()?,
                    flag,
                    request,
                    m.getattr("_replies")?.extract()?,
                )
            } else {
                owui_remove_chat(account, id.extract()?, request).discard_result()
            };
            locked(&lock, operation)
        })
        .await
    })
}

#[pyfunction]
fn owui_discard_request(request: Value, aid: i64, fid: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let m = py.import("owui")?;
            let account = request_account(py, &request, aid)?.unbind();
            let id = m.call_method1("_owui_id", (fid, m.getattr("NO_FILE")?))?;
            let lock = m.call_method1("_file_lock", (aid,))?;
            locked(
                &lock,
                owui_remove_draft(
                    account,
                    aid.into_pyobject(py)?.into_any().unbind(),
                    id.unbind(),
                    request,
                ),
            )
        })
        .await
    })
}

#[pyfunction]
fn owui_resolve_request(request: Value, aid: i64, chat: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let account = Python::attach(|py| request_account(py, &request, aid).map(Bound::unbind))?;
        io.wait(|py| {
            let operation = crate::owui_requests::submission::owui_resolve_turn(
                account.clone_ref(py),
                chat,
                body.clone_ref(py),
            );
            py.import("studio_native")?
                .call_method1("execute", (operation,))
        })
        .await?;
        Python::attach(|py| {
            py.import("owui")?.getattr("log")?.call_method1(
                "info",
                (
                    "owui %d: пауза решена (%s)",
                    account.getattr(py, "id")?,
                    body.getattr(py, "action")?,
                ),
            )?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn owui_event_request(request: Value, aid: i64) -> Task {
    Task::new(move |io| async move {
        let user = Python::attach(|py| {
            request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")
                .map(Bound::unbind)
        })?;
        let watch = io
            .wait(|py| {
                let account = py.import("owui")?.call_method1("load", (&user, aid))?;
                py.import("owui_link")?.call_method1("watch", (account,))
            })
            .await?;
        Python::attach(|py| {
            let digest = request.bind(py).getattr("state")?.getattr("digest")?;
            py.import("owui")?
                .call_method1("_Watch", (aid, watch, digest, user))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn owui_publish_request(request: Value, aid: i64, chat: Value, body: Value, refresh: bool) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let source = py
                    .import("owui_share")?
                    .call_method1("_source", (&request, aid, &chat))?;
                let lock = py.import("owui")?.call_method1("chat_lock", (aid, &chat))?;
                let op = owui_share_chat(
                    source.get_item(0)?.unbind(),
                    chat,
                    source.get_item(1)?.cast_into()?.unbind(),
                    request,
                    body,
                    refresh,
                );
                locked(&lock, op)
            })
            .await?;
        if !refresh {
            Python::attach(|py| {
                py.import("owui_share")?
                    .getattr("log")?
                    .call_method1("info", ("owui %d: ссылка «Поделиться» создана", aid))
                    .map(drop)
            })?;
        }
        Ok(result)
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owui_manage_chat, m)?)?;
    m.add_function(wrap_pyfunction!(owui_discard_request, m)?)?;
    m.add_function(wrap_pyfunction!(owui_resolve_request, m)?)?;
    m.add_function(wrap_pyfunction!(owui_event_request, m)?)?;
    m.add_function(wrap_pyfunction!(owui_publish_request, m)?)?;
    m.add_function(wrap_pyfunction!(owui_fetch_certificate, m)?)?;
    m.add_function(wrap_pyfunction!(owui_configure, m)?)?;
    m.add_function(wrap_pyfunction!(owui_end_session, m)?)?;
    m.add_function(wrap_pyfunction!(owui_tree, m)?)?;
    m.add_function(wrap_pyfunction!(owui_list_chats, m)?)?;
    m.add_function(wrap_pyfunction!(owui_chat_activity, m)?)?;
    m.add_function(wrap_pyfunction!(owui_remove_chat, m)?)?;
    m.add_function(wrap_pyfunction!(owui_relay, m)?)?;
    m.add_function(wrap_pyfunction!(owui_remove_draft, m)?)?;
    m.add_function(wrap_pyfunction!(owui_snapshot_chat, m)?)?;
    m.add_function(wrap_pyfunction!(owui_share_chat, m)?)
}
