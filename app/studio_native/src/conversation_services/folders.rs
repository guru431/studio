//! Операции над папками Studio и MCP. Сеанс остаётся открыт до выпуска
//! билета на загрузку и закрывается также при ошибке или отмене.
use super::{db, uid};
use crate::agent_json::json_bytes;
use crate::async_task::{Io, Task, Value};
use crate::personal_delivery::{personal_archive_reply, personal_inventory};
use crate::personal_files::{personal_listing, personal_trash, personal_zip};
use crate::personal_requests::{
    personal_copy_body, personal_get_ticket, personal_local_entries, personal_lookup_entry,
    personal_post_reply, personal_reply_field,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

async fn post(
    io: &Io,
    session: &Value,
    route: &str,
    data: Value,
    limit: Value,
    timeout: Value,
) -> PyResult<Value> {
    let result = io
        .wait(|py| {
            let options = obj!(py,
            "content"=>json_bytes(data.bind(py), true, false, None, true)?,
            "content_type"=>"application/json", "reply_max"=>limit, "timeout"=>timeout);
            py.import("mcp_contracts")?.call_method(
                "call",
                (session, "POST", format!("/files/{route}")),
                Some(&options),
            )
        })
        .await?;
    Python::attach(|py| {
        let result = result.bind(py);
        personal_post_reply(
            result.get_item(0)?.extract()?,
            &result.get_item(1)?,
            &py.import("mcp_contracts")?.getattr("_failed")?,
        )
        .map(Bound::unbind)
    })
}

#[pyfunction]
fn personal_post(session: Value, route: String, data: Value, limit: Value, timeout: Value) -> Task {
    Task::new(move |io| async move { post(&io, &session, &route, data, limit, timeout).await })
}

#[pyfunction]
fn personal_stat(session: Value, path: String, timeout: Value) -> Task {
    Task::new(move |io| async move {
        let (parent, name) = path.rsplit_once('/').unwrap_or(("", &path));
        let (data, limit) = Python::attach(|py| -> PyResult<_> {
            Ok((
                obj!(py,"path"=>parent).into_any().unbind(),
                py.import("my_files")?.getattr("LIST_MAX")?.unbind(),
            ))
        })?;
        let reply = post(&io, &session, "list", data, limit, timeout).await?;
        Python::attach(|py| {
            let app = py.import("my_files")?;
            Ok(personal_lookup_entry(
                reply.bind(py),
                &name.into_pyobject(py)?.into_any(),
                app.getattr("NAME_MAX")?.extract()?,
                &app.getattr("_not_found")?,
            )?
            .into_any()
            .unbind())
        })
    })
}

#[pyfunction]
fn personal_servers_view(request: Value, sections: bool) -> Task {
    Task::new(move |io| async move {
        let user = Python::attach(|py| uid(request.bind(py)).map(Bound::unbind))?;
        let declared = io
            .wait(|py| py.import("my_files")?.call_method1("_declared", (&user,)))
            .await?;
        Python::attach(|py| {
            let app = py.import("my_files")?;
            let local = app
                .call_method("studio_files", (&user,), Some(&obj!(py,"limit"=>1)))?
                .is_truthy()?;
            let source = app.getattr("STUDIO_FILE_SOURCES")?;
            let catalog = (
                source.extract()?,
                app.getattr("STUDIO_SECTIONS")?,
                app.getattr("CHUNK")?,
            );
            Ok(personal_inventory(
                &db(py)?,
                user.bind(py),
                declared.bind(py),
                local,
                sections,
                catalog,
            )?
            .into_any()
            .unbind())
        })
    })
}

#[pyfunction]
fn personal_folder(
    request: Value,
    sid: Value,
    action: String,
    body: Value,
    page: Option<(Value, Value, Value, Value)>,
) -> Task {
    Task::new(move |io| async move {
        let prepared = Python::attach(|py| {
            let app = py.import("my_files")?;
            let body = body.bind(py);
            let validate = app.getattr("_path")?;
            if action == "list" && sid.bind(py).eq(0)? {
                let (after, section, sort, direction) =
                    page.ok_or_else(|| PyValueError::new_err("page"))?;
                let rows = personal_local_entries(
                    uid(request.bind(py))?.extract()?,
                    &body.getattr("path")?,
                    after.bind(py),
                    section.bind(py),
                    (sort.into_bound(py), direction.into_bound(py)),
                    (
                        app.getattr("ID_RE")?,
                        app.getattr("studio_file_entries")?,
                        app.getattr("_not_found")?,
                    ),
                )?;
                return Ok((true, rows.unbind()));
            }
            let input = match action.as_str() {
                "list" | "zip" => {
                    validate.call((body.getattr("path")?,), Some(&obj!(py,"root"=>true)))?
                }
                "ticket" => validate.call1((body.getattr("path")?,))?,
                "copy" => personal_copy_body(body, &validate)?.into_any(),
                "delete" | "mkdir" | "trash" | "restore" => py.None().into_bound(py),
                _ => return Err(PyValueError::new_err("action")),
            };
            Ok((false, input.unbind()))
        })?;
        if prepared.0 {
            return Ok(prepared.1);
        }
        io.wait(|py| {
            let server = py
                .import("my_files")?
                .call_method1("_server", (request, sid))?;
            py.import("studio_native")?.call_method1(
                "within",
                (
                    server,
                    wrap_pyfunction!(remote_folder, py)?,
                    action,
                    body,
                    prepared.1,
                ),
            )
        })
        .await
    })
}

#[pyfunction]
fn remote_folder(server: Value, action: String, body: Value, input: Value) -> Task {
    Task::new(move |io| async move {
        let session = Python::attach(|py| server.bind(py).get_item(0).map(Bound::unbind))?;
        if action == "ticket" {
            return Python::attach(|py| {
                let app = py.import("my_files")?;
                Ok(personal_get_ticket(
                    session.bind(py),
                    input.bind(py),
                    body.bind(py).getattr("preview")?.extract()?,
                    &app.getattr("preview_kind")?,
                    &app.getattr("_ticket")?,
                    &py.import("mcp_client")?.getattr("refused")?,
                )?
                .into_any()
                .unbind())
            });
        }
        let route = action.as_str();
        let (data, name, limit, timeout) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("my_files")?;
            let mcp = py.import("mcp_client")?;
            let body = body.bind(py);
            let mut filename = None;
            let data = match route {
                "list" => obj!(py,"path"=>&input),
                "trash" => PyDict::new(py),
                "mkdir" | "delete" => {
                    obj!(py,"path"=>app.call_method1("_path",(body.getattr("path")?,))?)
                }
                "restore" => obj!(py,"id"=>body.getattr("id")?),
                "copy" => input.bind(py).cast::<PyDict>()?.clone(),
                "zip" => {
                    let result = personal_zip(
                        input.bind(py).extract()?,
                        body.getattr("exclude")?.cast()?,
                        app.getattr("NAME_MAX")?.extract()?,
                    );
                    match result {
                        Err(e) if e.is_instance_of::<PyValueError>(py) => {
                            return Err(PyErr::from_value(mcp.call_method1(
                                "refused",
                                ("Неверное имя файла", "invalid", 422),
                            )?));
                        }
                        other => {
                            let (args, name) = other?;
                            filename = Some(name);
                            args
                        }
                    }
                }
                _ => return Err(PyValueError::new_err("action")),
            };
            let limit = if matches!(route, "list" | "trash") {
                app.getattr("LIST_MAX")?
            } else {
                py.import("mcp_contracts")?.getattr("REPLY_MAX")?
            };
            let timeout = if matches!(route, "copy" | "zip") {
                app.getattr("ZIP_SEC")?
            } else {
                mcp.getattr("TIMEOUT")?
            };
            Ok((
                data.into_any().unbind(),
                filename,
                limit.unbind(),
                timeout.unbind(),
            ))
        })?;
        let reply = post(&io, &session, route, data, limit, timeout).await?;
        Python::attach(|py| {
            let app = py.import("my_files")?;
            let reply = reply.bind(py);
            let out = match route {
                "list" => personal_listing(
                    reply, input.bind(py).extract()?, app.getattr("NAME_MAX")?.extract()?,
                    app.getattr("ENTRIES_MAX")?.extract()?, app.getattr("PREVIEW_MEDIA")?.cast()?, &app.getattr("PREVIEW_TEXT")?,
                )?.into_any(),
                "trash" => personal_trash(reply, app.getattr("ENTRIES_MAX")?.extract()?)?.into_any(),
                "mkdir" | "restore" => personal_reply_field(reply, "path")?.into_any(),
                "delete" => personal_reply_field(reply, "id")?.into_any(),
                "copy" => obj!(py,"path"=>app.call_method1("_path",(reply.call_method1("get",("path",))?,))?).into_any(),
                "zip" => match personal_archive_reply(
                    session.bind(py), reply, &name.into_pyobject(py)?, &app.getattr("_ticket")?,
                )? {
                    Some(result) => result.into_any(),
                    None => return Err(PyErr::from_value(py.import("mcp_client")?.call_method1("refused", ("MCP не вернул архив",))?)),
                },
                _ => return Err(PyValueError::new_err("action")),
            };
            Ok(out.unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(personal_post, m)?)?;
    m.add_function(wrap_pyfunction!(personal_stat, m)?)?;
    m.add_function(wrap_pyfunction!(personal_servers_view, m)?)?;
    m.add_function(wrap_pyfunction!(personal_folder, m)?)?;
    Ok(())
}
