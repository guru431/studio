//! Публичные ссылки. Секреты остаются в теле запроса, доступ к медиа
//! сверяется по владельцу и защищённым источникам до отправки снимка.
use super::{db, uid};
use crate::async_task::{Task, Value};
use crate::bounded_body::read_limited;
use crate::content_delivery::{delivery_item, delivery_pin_failure};
use crate::dialog_copies::{share_read_visitor, share_seal_existing};
use crate::dialog_delivery::build_snapshot;
use crate::dialog_links::{
    dialog_disown_links, dialog_public_link, dialog_revoke_chat_link, dialog_revoke_item_link,
    dialog_revoke_link, dialog_snapshot_has_file,
};
use crate::share_views::share_encoded;
use crate::sqlite::Obj;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
fn chat_public_guard(request: Value, next: Value) -> Task {
    Task::new(move |io| async move {
        let bounded = Python::attach(|py| {
            let req = request.bind(py);
            if !req.getattr("method")?.eq("POST")? {
                return Ok(false);
            }
            req.getattr("url")?
                .getattr("path")?
                .call_method1("startswith", (("/share/", "/f/"),))?
                .is_truthy()
        })?;
        if bounded {
            let body = io
                .wait(|py| {
                    let cap = py
                        .import("chat_shares")?
                        .getattr("PUBLIC_BODY_MAX")?
                        .extract()?;
                    let read = read_limited(&request.bind(py).call_method0("stream")?, cap)?;
                    py.import("studio_native")?.call_method1("execute", (read,))
                })
                .await?;
            if Python::attach(|py| body.is_none(py)) {
                return Python::attach(|py| {
                    let app = py.import("chat_shares")?;
                    let detail = obj!(py, "code"=>"too_big", "message"=>"слишком большой запрос");
                    let options =
                        obj!(py, "status_code"=>413, "headers"=>app.getattr("PUBLIC_HEADERS")?);
                    app.call_method("JSONResponse", (obj!(py,"detail"=>detail),), Some(&options))
                        .map(Bound::unbind)
                });
            }
            Python::attach(|py| request.setattr(py, "_body", body))?;
        }
        io.wait(|py| next.bind(py).call1((request,))).await
    })
}

#[pyfunction]
fn chat_share_origin(request: &Obj<'_>) -> PyResult<()> {
    let py = request.py();
    if py
        .import("auth")?
        .call_method1("foreign_origin", (request,))?
        .is_truthy()?
        || request
            .getattr("headers")?
            .call_method1("get", ("sec-fetch-site",))?
            .eq("cross-site")?
    {
        return Err(PyErr::from_value(py.import("chat_shares")?.call_method1(
            "_refuse",
            (403, "origin", "откройте ссылку в браузере"),
        )?));
    }
    Ok(())
}

#[pyfunction]
fn chat_share_visitor<'py>(access: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = access.py();
    let app = py.import("chat_shares")?;
    let digest = py.import("security")?.call_method1("digest", (access,))?;
    let row = share_read_visitor(
        &db(py)?,
        app.getattr("LIVE")?.extract()?,
        &digest,
        &py.import("clock")?.getattr("NOW")?,
    )?;
    if row.eq("expired")? {
        return Err(PyErr::from_value(app.call_method1(
            "_refuse",
            (
                404,
                "share_view_expired",
                "время просмотра истекло — введите PIN снова",
            ),
        )?));
    }
    if row.is_none() {
        return Err(PyErr::from_value(app.call_method0("_refuse")?));
    }
    Ok(row)
}

#[pyfunction]
fn chat_share_access<'py>(token_hash: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = token_hash.py();
    let app = py.import("chat_shares")?;
    let row = dialog_public_link(
        &db(py)?,
        app.getattr("LIVE")?.extract()?,
        token_hash,
        &py.import("clock")?.call_method0("NOW")?,
    )?;
    if row.is_none() {
        return Err(PyErr::from_value(app.call_method0("_refuse")?));
    }
    Ok(row)
}

#[pyfunction]
fn chat_share_pin_failed(request: &Obj<'_>, row: &Obj<'_>, reserved: i64) -> PyResult<()> {
    let py = request.py();
    let app = py.import("chat_shares")?;
    let user = row.get_item("user_id")?;
    let address = py.import("auth")?.call_method1("client_ip", (request,))?;
    let detail = app.call_method1(
        "_detail",
        (row.get_item("agent_id")?, row.get_item("item_kind")?),
    )?;
    let max = app.getattr("FAILS_MAX")?.extract()?;
    let pause = app.getattr("PIN_FAILS")?.extract()?;
    let Some(fails) = delivery_pin_failure(
        &db(py)?,
        row,
        &address,
        &detail,
        &py.import("security_log")?.getattr("record")?,
        reserved,
        (max, pause),
    )?
    else {
        return Ok(());
    };
    let notice = obj!(py,
        "ru"=>format!("Ссылка «Поделиться» отключена: {max} неверных PIN"),
        "en"=>format!("Shared link disabled: {max} incorrect PINs"));
    let tag = format!("share-{}", row.get_item("id")?);
    let push = py.import("push")?;
    push.call_method(
        "notify_later",
        (&user, notice, "settings/security", tag),
        Some(&obj!(py,"title"=>push.getattr("STUDIO")?)),
    )?;
    app.getattr("log")?.call_method1(
        "info",
        (
            "пользователь %d: ссылка отозвана после %d неверных PIN",
            user,
            fails,
        ),
    )?;
    Err(PyErr::from_value(app.call_method0("_refuse")?))
}

#[pyfunction]
fn chat_seal_snapshots(py: Python<'_>) -> PyResult<usize> {
    let app = py.import("chat_shares")?;
    app.call_method0("_expire")?;
    let count = share_seal_existing(
        &db(py)?,
        &py.import("security")?.getattr("encrypt")?,
        &app.getattr("PLACEHOLDER_RAW")?,
    )?;
    if count > 0 {
        app.getattr("log")?.call_method1(
            "info",
            ("ссылки «Поделиться»: зашифровано снимков — %d", count),
        )?;
    }
    Ok(count)
}

#[pyfunction]
fn chat_disown_snapshots(py: Python<'_>) -> PyResult<i64> {
    let count = dialog_disown_links(&db(py)?)?;
    if count != 0 {
        py.import("chat_shares")?.getattr("log")?.call_method1(
            "info",
            (
                "ссылки «Поделиться»: удалено ссылок участников на чужие компьютеры — %d",
                count,
            ),
        )?;
    }
    Ok(count)
}

#[pyfunction]
fn chat_encode_snapshot<'py>(snapshot: &Dict<'py>) -> PyResult<Obj<'py>> {
    let py = snapshot.py();
    let app = py.import("chat_shares")?;
    let maximum = app.getattr("MAX_SNAPSHOT")?.extract()?;
    let count = app.getattr("MAX_MESSAGES")?.extract()?;
    match share_encoded(snapshot, maximum, count) {
        Err(err) if err.is_instance_of::<PyValueError>(py) => Err(PyErr::from_value(
            app.call_method1("_refuse", (422, "invalid", "неверные данные переписки"))?,
        )),
        Err(err) => Err(err),
        Ok(None) => Err(PyErr::from_value(app.call_method1(
            "_refuse",
            (413, "share_size", "переписка слишком большая для ссылки"),
        )?)),
        Ok(Some(raw)) => Ok(raw),
    }
}

#[pyfunction]
pub(crate) fn chat_regular_snapshot<'py>(
    user: &Obj<'py>,
    id: &Obj<'py>,
    reasoning: bool,
) -> PyResult<(Dict<'py>, Bound<'py, PyList>)> {
    let py = user.py();
    let chat = py.import("chat")?;
    let row = chat.call_method1(
        "unprotected",
        (chat.call_method1("_chat_row", (user, id))?,),
    )?;
    let atts = chat.call_method1("_attachments", (id,))?;
    let policy = py.import("protected_policy")?.getattr("require_media")?;
    let (snapshot, files) = build_snapshot(
        &row.get_item("title")?,
        &chat.call_method1("_messages", (id,))?,
        atts.cast()?,
        reasoning,
        &chat.getattr("_message_out")?,
        |media| {
            policy.call1((user, false, media))?;
            Ok(!dialog_snapshot_has_file(&db(py)?, media, user)?.is_none())
        },
    )?;
    chat_encode_snapshot(&snapshot)?;
    Ok((snapshot, files))
}

#[pyfunction]
fn chat_share_agent_source<'py>(
    request: &Obj<'py>,
    aid: &Obj<'py>,
    pid: &Obj<'py>,
    session_id: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = request.py();
    let code = py.import("claude_code")?;
    code.call_method1("own_agent", (request, aid))?;
    code.call_method1("check_pid", (pid,))?;
    code.call_method1("check_chat", (session_id,))?;
    let engine = code.call_method1("chat_engine", (request, aid, session_id))?;
    Ok(obj!(py,"agent_id"=>aid,"project"=>pid,"session_id"=>session_id,"engine"=>engine))
}

#[pyfunction]
fn chat_agent_link(request: Value, aid: Value, pid: Value, session: Value, revoke: bool) -> Task {
    Task::new(move |io| async move {
        let source = Python::attach(|py| {
            chat_share_agent_source(
                request.bind(py),
                aid.bind(py),
                pid.bind(py),
                session.bind(py),
            )
            .map(Bound::unbind)
        })?;
        if revoke {
            return Python::attach(|py| {
                let app = py.import("chat_shares")?;
                app.call_method1("_own_computer", (&request, aid))?;
                let row = app.call_method("_owned", (&request,), Some(source.bind(py)))?;
                if row.is_truthy()? {
                    dialog_revoke_link(&db(py)?, &row.get_item("id")?)?;
                    app.call_method1("_journal", (request, "share_revoke", source))?;
                }
                Ok(py.None())
            });
        }
        io.wait(|py| {
            let options = obj!(py,"project"=>pid,"chat"=>session,"before"=>py.None(),"limit"=>1);
            py.import("claude_code")?
                .call_method("ask", (&request, aid, "history"), Some(&options))
        })
        .await?;
        Python::attach(|py| {
            let app = py.import("chat_shares")?;
            let row = app.call_method("_owned", (&request,), Some(source.bind(py)))?;
            app.call_method1("_out", (row, request)).map(Bound::unbind)
        })
    })
}

#[pyfunction]
pub(crate) fn chat_shareable<'py>(
    kind: &str,
    user: &Obj<'py>,
    id: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = user.py();
    let app = py.import("chat_shares")?;
    let row = app.getattr("_ROWS")?.get_item(kind)?.call1((user, id))?;
    if let Some(issue) = delivery_item(
        &db(py)?,
        kind,
        &row,
        &app.getattr("GALLERY_FEEDS")?,
        &py.import("mcp_sections")?.getattr("require_media_share")?,
    )? {
        return Err(PyErr::from_value(
            app.call_method1("_refuse", (409, "protected", issue))?,
        ));
    }
    Ok(row)
}

#[pyfunction]
fn chat_owned_share<'py>(
    request: &Obj<'py>,
    id: &Obj<'py>,
    kind: Option<&str>,
    revoke: bool,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    let app = py.import("chat_shares")?;
    let user = uid(request)?;
    let source = if let Some(kind) = kind {
        // Отзыв остаётся доступен владельцу после включения защиты источника.
        if revoke {
            app.getattr("_ROWS")?.get_item(kind)?.call1((&user, id))?;
            if dialog_revoke_item_link(&db(py)?, &kind.into_pyobject(py)?.into_any(), id, &user)?
                != 0
            {
                app.call_method1(
                    "_journal",
                    (request, "share_revoke", obj!(py,"item_kind"=>kind)),
                )?;
            }
            return Ok(py.None().into_bound(py));
        }
        chat_shareable(kind, &user, id)?;
        obj!(py,"item_kind"=>kind,"item_id"=>id)
    } else {
        py.import("chat")?.call_method1("_chat_row", (&user, id))?;
        if revoke {
            if dialog_revoke_chat_link(&db(py)?, id, &user)? != 0 {
                app.call_method1("_journal", (request, "share_revoke", PyDict::new(py)))?;
            }
            return Ok(py.None().into_bound(py));
        }
        obj!(py,"chat_id"=>id)
    };
    let row = app.call_method("_owned", (request,), Some(&source))?;
    app.call_method1("_out", (row, request))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_public_guard, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_origin, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_visitor, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_access, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_pin_failed, m)?)?;
    m.add_function(wrap_pyfunction!(chat_seal_snapshots, m)?)?;
    m.add_function(wrap_pyfunction!(chat_disown_snapshots, m)?)?;
    m.add_function(wrap_pyfunction!(chat_encode_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(chat_regular_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_agent_source, m)?)?;
    m.add_function(wrap_pyfunction!(chat_agent_link, m)?)?;
    m.add_function(wrap_pyfunction!(chat_shareable, m)?)?;
    m.add_function(wrap_pyfunction!(chat_owned_share, m)?)?;
    Ok(())
}
