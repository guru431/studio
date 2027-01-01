//! Публичные ссылки на файлы проектов и MCP. Повторно проверяем получателя
//! после хеширования и привязку файла после каждого сетевого ожидания.
use crate::async_task::{Task, Value};
use crate::personal_delivery::{personal_link_issue, personal_return_snapshot};
use crate::personal_flow::personal_range_stream;
use crate::personal_listing::personal_snapshot_range;
use crate::personal_preview::{personal_open_request, personal_verify_entry};
use crate::personal_requests::{personal_snapshot_file, personal_snapshot_open};
use crate::project_link_delivery::{
    ProjectDownload, project_link_issued, project_link_url, project_link_verified,
};
use crate::shared_files::{shared_audience, shared_password};
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySlice, PyTuple};

fn gone(py: Python<'_>) -> PyResult<PyErr> {
    Ok(PyErr::from_value(
        py.import("my_files")?.call_method0("_gone")?,
    ))
}

// Один слот на ссылку и адрес. Снимок удерживается до закрытия ответа,
// поэтому следующие Range не перемещают курсор файла текущей выдачи.
#[pyfunction]
fn personal_snapshot_context(
    session: Value,
    row: Value,
    path: Value,
    key: Value,
    expires: f64,
) -> Task {
    Task::new(move |io| async move {
        let (snapshot, size, cached) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("my_files")?;
            let size = row.bind(py).get_item("size")?.extract::<u64>()?;
            let (file, cached) = personal_snapshot_file(
                app.getattr("LINK_SNAPSHOTS")?.cast()?,
                key.bind(py),
                &py.import("tempfile")?.getattr("TemporaryFile")?,
                &py.import("state")?.getattr("CFG")?.getattr("tmp_dir")?,
                &app.getattr("_gone")?,
            )?;
            Ok((file.unbind(), size, cached))
        })?;
        let verified = async {
            let content = if cached {
                None
            } else {
                let read = io
                    .wait(|py| {
                        py.import("my_files")?.call_method(
                            "_link_content",
                            (&session, path, &snapshot),
                            Some(&obj!(py,"expected_size"=>size)),
                        )
                    })
                    .await;
                Some(Python::attach(|py| match read {
                    Err(e)
                        if e.is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?) =>
                    {
                        Err(gone(py)?)
                    }
                    other => other,
                })?)
            };
            Python::attach(|py| {
                let app = py.import("my_files")?;
                let digest = match content {
                    Some(read) => read.bind(py).get_item(0)?,
                    None => py.None().into_bound(py),
                };
                personal_snapshot_open(
                    row.bind(py),
                    cached,
                    &digest,
                    &app.getattr("_plain")?,
                    session.bind(py),
                    &app.getattr("_require_live_link")?,
                    &app.getattr("_gone")?,
                )
            })
        }
        .await;
        let checked = verified.is_ok();
        let result = match verified {
            Ok(()) => io.emit(Python::attach(|py| snapshot.clone_ref(py))).await,
            Err(error) => Err(error),
        };
        Python::attach(|py| {
            let app = py.import("my_files")?;
            let timing = (expires, py.import("clock")?.call_method0("NOW")?.extract()?);
            let budget = (
                size,
                app.getattr("LINK_CACHE_MAX")?.extract()?,
                app.getattr("LINK_CACHE_BYTES")?.extract()?,
            );
            let schedule = (
                py.import("asyncio")?.getattr("get_running_loop")?,
                app.getattr("_drop_snapshot")?,
            );
            personal_return_snapshot(
                app.getattr("LINK_SNAPSHOTS")?.cast()?,
                key.bind(py),
                snapshot.bind(py),
                checked,
                timing,
                budget,
                schedule,
            )?;
            result?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn link_range(stack: Value, request: Value, fields: Py<PyTuple>) -> Task {
    Task::new(move |io| async move {
        let (opened, lid, issued, row, (session, path, name)): (
            Value,
            Value,
            Value,
            Value,
            (Value, Value, Value),
        ) = Python::attach(|py| fields.bind(py).extract())?;
        io.wait(|py| {
            stack
                .bind(py)
                .call_method1("push_async_callback", (session.getattr(py, "close")?,))?;
            py.import("my_files")?
                .call_method1("_link_metadata", (&session, &row, &path))
        })
        .await?;
        let (status, start, length, headers, expires) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("my_files")?;
            let public = py.import("chat_shares")?.getattr("PUBLIC_HEADERS")?;
            let (status, start, length, headers, expires) = personal_snapshot_range(
                request.bind(py),
                row.bind(py),
                name.bind(py),
                issued.bind(py),
                &app.getattr("OPEN_SEC")?,
                public.cast()?,
                &py.import("media")?.getattr("disposition")?,
            )?;
            Ok((status, start, length, headers.unbind(), expires.unbind()))
        })?;
        if status == 416 {
            return Python::attach(|py| {
                py.import("my_files")?
                    .call_method(
                        "Response",
                        (),
                        Some(&obj!(py,"status_code"=>416,"headers"=>headers)),
                    )
                    .map(Bound::unbind)
            });
        }
        io.wait(|py| {
            let app = py.import("my_files")?;
            let slot =
                app.call_method1("_link_slot", (&lid, app.call_method1("_ip", (request,))?))?;
            stack.bind(py).call_method1("enter_async_context", (slot,))
        })
        .await?;
        let snapshot = io
            .wait(|py| {
                let key = py.import("security")?.call_method1("digest", (opened,))?;
                let file = py
                    .import("my_files")?
                    .call_method1("_link_snapshot", (&session, row, path, key, expires))?;
                stack.bind(py).call_method1("enter_async_context", (file,))
            })
            .await?;
        Python::attach(|py| {
            let chunk = py.import("media")?.getattr("CHUNK")?.extract()?;
            let transfer = personal_range_stream(snapshot, start, length, lid, session, chunk);
            let chunks = py
                .import("studio_native")?
                .call_method1("stream", (transfer,))?;
            let options = obj!(py,"media_type"=>"application/octet-stream","status_code"=>status,"headers"=>headers);
            py.import("mcp_sections")?
                .call_method(
                    "ArtifactStream",
                    (stack.call_method0(py, "pop_all")?, chunks),
                    Some(&options),
                )
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn personal_link_download(request: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let request = request.bind(py);
            let (project, fields) =
                personal_open_request(&py.import("state")?.getattr("DB")?, request)?;
            if project {
                return py.import("project_links")?.call_method1(
                    "download",
                    (
                        request,
                        fields.get_item(0)?,
                        fields.get_item(1)?,
                        fields.get_item(2)?,
                    ),
                );
            }
            let stack = py.import("contextlib")?.call_method0("AsyncExitStack")?;
            py.import("studio_native")?.call_method1(
                "within",
                (stack, wrap_pyfunction!(link_range, py)?, request, fields),
            )
        })
        .await
    })
}

#[pyfunction]
fn metadata(_timeout: Value, session: Value, path: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("my_files")?;
            app.call_method(
                "_entry",
                (session, path),
                Some(&obj!(py,"timeout"=>app.getattr("LINK_METADATA_SEC")?)),
            )
        })
        .await
    })
}

#[pyfunction]
fn personal_link_metadata(session: Value, row: Value, path: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let seconds = py.import("my_files")?.getattr("LINK_METADATA_SEC")?;
                let timeout = py.import("asyncio")?.call_method1("timeout", (seconds,))?;
                py.import("studio_native")?.call_method1(
                    "within",
                    (timeout, wrap_pyfunction!(metadata, py)?, &session, path),
                )
            })
            .await;
        Python::attach(|py| {
            let app = py.import("my_files")?;
            let entry = match result {
                Err(err)
                    if err.is_instance_of::<pyo3::exceptions::PyTimeoutError>(py)
                        || err.is_instance(py, &app.getattr("HTTPException")?) =>
                {
                    return Err(gone(py)?);
                }
                other => other?,
            };
            personal_verify_entry(
                entry.bind(py),
                row.bind(py),
                session.bind(py),
                &app.getattr("_require_live_link")?,
                &app.getattr("_gone")?,
            )?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn link_hash(_slot: Value, session: Value, path: Value, size: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                py.import("my_files")?.call_method(
                    "_link_content",
                    (session, path),
                    Some(&obj!(py,"expected_size"=>size)),
                )
            })
            .await;
        Python::attach(|py| match result {
            Err(err) if err.is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?) => {
                Err(PyErr::from_value(
                    py.import("mcp_client")?
                        .call_method1("refused", ("Файл MCP недоступен",))?,
                ))
            }
            other => other,
        })
    })
}

#[pyfunction]
fn capture_link(server: Value, request: Value, uid: i64, path: Value) -> Task {
    Task::new(move |io| async move {
        let session = Python::attach(|py| server.bind(py).get_item(0).map(Bound::unbind))?;
        let entry = io
            .wait(|py| {
                py.import("my_files")?
                    .call_method1("_entry", (&session, &path))
            })
            .await?;
        let result = io
            .wait(|py| {
                let app = py.import("my_files")?;
                let slot = app.call_method1(
                    "_link_slot",
                    (format!("owner:{uid}"), app.call_method1("_ip", (request,))?),
                )?;
                let size = entry.bind(py).get_item("size")?;
                py.import("studio_native")?.call_method1(
                    "within",
                    (slot, wrap_pyfunction!(link_hash, py)?, &session, path, size),
                )
            })
            .await?;
        Python::attach(|py| {
            let stamp = py
                .import("mcp_sources")?
                .call_method1("stamp", (session.getattr(py, "stamp")?,))?;
            (entry, stamp, result).into_py_any(py)
        })
    })
}

#[pyfunction]
pub(crate) fn personal_create_link(uid: i64, sid: i64, path: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let mcp = py.import("mcp_client")?;
                let app = py.import("my_files")?;
                if mcp
                    .call_method1("row", (uid, sid))?
                    .get_item("protected")?
                    .is_truthy()?
                {
                    return Err(PyErr::from_value(mcp.call_method1(
                        "refused",
                        (app.getattr("PROTECTED")?, "protected", 409),
                    )?));
                }
                let server = app.call_method1("_server", (&request, sid))?;
                py.import("studio_native")?.call_method1(
                    "within",
                    (
                        server,
                        wrap_pyfunction!(capture_link, py)?,
                        &request,
                        uid,
                        &path,
                    ),
                )
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("my_files")?;
            let state = py.import("state")?;
            let auth = py.import("auth")?;
            let mcp = py.import("mcp_client")?;
            let request = request.bind(py);
            let result = result.bind(py);
            let bytes = result.get_item(2)?;
            let limits = (
                app.getattr("LINKS_MAX")?.extract()?,
                app.getattr("LINK_SEC")?.extract()?,
            );
            let calls = (
                py.import("security")?.into_any(),
                py.import("clock")?.getattr("NOW")?,
                py.import("secrets")?.getattr("token_urlsafe")?,
                py.import("uuid")?.getattr("uuid4")?,
            );
            let checks = (
                mcp.getattr("row")?,
                py.import("mcp_sources")?.getattr("stamp")?,
                mcp.getattr("refused")?,
                auth.getattr("recheck")?,
            );
            let source = (
                uid.into_bound_py_any(py)?,
                sid.into_bound_py_any(py)?,
                result.get_item(1)?,
            );
            let content = (
                path.into_bound(py),
                result.get_item(0)?,
                bytes.get_item(0)?,
                bytes.get_item(1)?.extract()?,
            );
            let (token, id, expires) = personal_link_issue(
                &state.getattr("DB")?,
                request,
                source,
                content,
                limits,
                calls,
                checks,
            )?;
            let record = obj!(py,"digest"=>request.getattr("state")?.getattr("digest")?,"ip"=>auth.call_method1("client_ip",(request,))?);
            py.import("security_log")?.call_method(
                "record",
                (uid, "file_link_create"),
                Some(&record),
            )?;
            app.getattr("log")?.call_method1(
                "info",
                (
                    "пользователь %d: ссылка на файл %s, mcp %d",
                    uid,
                    id.get_item(PySlice::new(py, 0, 8, 1))?,
                    sid,
                ),
            )?;
            let url = project_link_url(
                request,
                token.extract()?,
                &auth.getattr("request_origin")?,
                &state.getattr("CFG")?,
            )?;
            Ok(obj!(py,"id"=>id,"url"=>url,"expires"=>expires)
                .into_any()
                .unbind())
        })
    })
}

#[pyfunction]
fn project_issue_link(
    body: Value,
    request: Value,
    providers: (Value, Value, Value, Value),
) -> Task {
    Task::new(move |io| async move {
        let (uid, names, password) = Python::attach(|py| -> PyResult<_> {
            let request = request.bind(py);
            let uid = request
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?
                .extract::<i64>()?;
            let names = shared_audience(
                body.bind(py),
                request,
                py.import("security")?.getattr("PASSWORD_MIN")?.extract()?,
                &py.import("email_accounts")?.getattr("limit_recipients")?,
                &py.import("fastapi")?.getattr("HTTPException")?,
            )?;
            Ok((uid, names.into_py_any(py)?, body.getattr(py, "password")?))
        })?;
        let hash = if Python::attach(|py| password.is_truthy(py))? {
            io.wait(|py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (py.import("security")?.getattr("hash_password")?, password),
                )
            })
            .await?
        } else {
            Python::attach(|py| py.None())
        };
        Python::attach(|py| {
            let app = py.import("project_links")?;
            let files = py.import("my_files")?;
            let auth = py.import("auth")?;
            let policy = (
                app.getattr("entries")?,
                py.import("clock")?.getattr("NOW")?,
                files.getattr("LINKS_MAX")?.extract()?,
                app.getattr("recipients")?,
            );
            let services = (
                app.getattr("HTTPException")?,
                files.getattr("_gone")?,
                py.import("security_log")?.getattr("record")?,
                auth.getattr("client_ip")?,
                app.getattr("url")?,
                auth.getattr("recheck")?,
            );
            let providers = (
                providers.0.into_bound(py),
                providers.1.into_bound(py),
                providers.2.into_bound(py),
                providers.3.into_bound(py),
            );
            Ok(project_link_issued(
                &py.import("state")?.getattr("DB")?,
                request.bind(py),
                body.bind(py),
                (uid, names.into_bound(py), hash.into_bound(py)),
                policy,
                providers,
                services,
            )?
            .into_any()
            .unbind())
        })
    })
}

#[pyfunction]
fn project_verify_link(body: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (row, id) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("project_links")?;
            let row = app.call_method(
                "live",
                (&request,),
                Some(&obj!(py,"token"=>body.getattr(py,"token")?)),
            )?;
            let id = shared_password(
                &row,
                body.bind(py),
                request.bind(py),
                py.import("email_accounts")?.as_any(),
                py.import("chat_shares")?.as_any(),
                &py.import("my_files")?.getattr("_ip")?,
                &app.getattr("HTTPException")?,
            )?;
            Ok((row.unbind(), id.map(Bound::unbind)))
        })?;
        let valid = if id.is_none() {
            true
        } else {
            let result = io
                .wait(|py| {
                    let args = (
                        py.import("security")?.getattr("verify_password")?,
                        body.getattr(py, "password")?,
                        row.bind(py).get_item("password_hash")?,
                    );
                    py.import("asyncio")?.call_method1("to_thread", args)
                })
                .await?;
            Python::attach(|py| result.is_truthy(py))?
        };
        Python::attach(|py| {
            let app = py.import("project_links")?;
            let files = py.import("my_files")?;
            let push = py.import("push")?;
            let password = (
                id.into_bound_py_any(py)?,
                body.bind(py).getattr("token")?,
                valid,
            );
            let readers = (
                app.getattr("live")?,
                app.getattr("entries")?,
                files.getattr("_gone")?,
            );
            let checks = (
                py.import("email_accounts")?.getattr("refund")?,
                files.getattr("_ip")?,
                py.import("auth")?.getattr("client_ip")?,
            );
            let failures = (
                py.import("security_log")?.getattr("record")?,
                push.getattr("notify_later")?,
                py.import("chat_shares")?.getattr("FAILS_MAX")?.extract()?,
                push.getattr("STUDIO")?,
            );
            project_link_verified(
                &py.import("state")?.getattr("DB")?,
                request.bind(py),
                row.bind(py),
                password,
                readers,
                checks,
                failures,
            )?
            .into_py_any(py)
        })
    })
}

fn readers<'py>(app: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    Ok((app.getattr("live")?, app.getattr("_choice")?))
}

#[pyfunction]
fn project_download_link(request: Value, id: Value, item: Value, session: Value) -> Task {
    Task::new(move |io| async move {
        let (uid, transfer) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("project_links")?;
            let request = request.bind(py);
            let row = app.call_method("live", (request,), Some(&obj!(py,"lid"=>id)))?;
            let checks = (
                py.import("security")?.getattr("digest")?,
                app.getattr("_choice")?,
                py.import("my_files")?.getattr("_gone")?,
            );
            let transfer = ProjectDownload::new(
                request,
                &row,
                item.bind(py),
                session.bind(py),
                &py.import("auth")?.getattr("COOKIE")?,
                checks,
            )?;
            Ok((row.get_item("user_id")?.unbind(), Py::new(py, transfer)?))
        })?;
        let response = io.wait(|py| {
            let app = py.import("project_links")?;
            let transfer = transfer.bind(py);
            let check = py.import("functools")?.call_method1("partial",(transfer.getattr("available")?,
                py.import("state")?.getattr("DB")?,&request,readers(&app)?,app.getattr("HTTPException")?))?;
            let options = obj!(py,"filename"=>transfer.getattr("filename")?,"cache"=>"no-store","live"=>check,"attachment"=>true);
            py.import("media")?.call_method("serve",(uid,transfer.getattr("media")?,&request),Some(&options))
        }).await?;
        Python::attach(|py| {
            let app = py.import("project_links")?;
            transfer
                .bind(py)
                .try_borrow()?
                .deliver(
                    &py.import("state")?.getattr("DB")?,
                    request.bind(py),
                    response.bind(py),
                    readers(&app)?,
                    &py.import("my_files")?.getattr("_gone")?,
                    &py.import("chat_shares")?.getattr("PUBLIC_HEADERS")?,
                )
                .map(Bound::unbind)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(personal_snapshot_context, m)?)?;
    m.add_function(wrap_pyfunction!(personal_link_metadata, m)?)?;
    m.add_function(wrap_pyfunction!(personal_link_download, m)?)?;
    m.add_function(wrap_pyfunction!(personal_create_link, m)?)?;
    m.add_function(wrap_pyfunction!(project_issue_link, m)?)?;
    m.add_function(wrap_pyfunction!(project_verify_link, m)?)?;
    m.add_function(wrap_pyfunction!(project_download_link, m)?)?;
    Ok(())
}
