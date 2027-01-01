//! Получатель файла, лимит одновременных проверок и сетевой снимок.
use super::{db, uid};
use crate::async_task::{Task, Value};
use crate::link_delivery::file_link_cards;
use crate::media_ledger::{file_link_list, file_link_revocation};
use crate::personal_delivery::personal_link_source;
use crate::personal_flow::personal_capture;
use crate::personal_listing::{personal_download_card, personal_issue_cookie};
use crate::personal_preview::personal_content_headers;
use crate::personal_requests::personal_open_slot;
use crate::sqlite::Obj;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PySlice};

#[pyfunction]
fn personal_links<'py>(request: &Obj<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = request.py();
    let rows = file_link_list(
        &db(py)?,
        &uid(request)?,
        &py.import("clock")?.call_method0("NOW")?,
    )?;
    let projects = py
        .import("project_links")?
        .call_method1("links", (request,))?;
    file_link_cards(&rows, &py.import("my_files")?.getattr("_plain")?, &projects)
}

#[pyfunction]
fn personal_revoke<'py>(request: &Obj<'py>, lid: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    let app = py.import("my_files")?;
    let user = uid(request)?;
    if !file_link_revocation(&db(py)?, &user, lid, &py.import("clock")?.getattr("NOW")?)? {
        return Err(PyErr::from_value(
            app.call_method1("_not_found", ("Ссылки нет",))?,
        ));
    }
    let digest = request.getattr("state")?.getattr("digest")?;
    let ip = py.import("auth")?.call_method1("client_ip", (request,))?;
    py.import("security_log")?.call_method(
        "record",
        (&user, "file_link_revoke"),
        Some(&obj!(py,"digest"=>digest,"ip"=>ip)),
    )?;
    app.getattr("log")?.call_method1(
        "info",
        (
            "пользователь %d: ссылка на файл %s отозвана",
            user,
            lid.get_item(PySlice::new(py, 0, 8, 1))?,
        ),
    )?;
    app.call_method("Response", (), Some(&obj!(py,"status_code"=>204)))
}

#[pyfunction]
fn personal_source<'py>(row: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = row.py();
    let item = personal_link_source(
        row,
        &py.import("mcp_client")?.getattr("row")?,
        &py.import("fastapi")?.getattr("HTTPException")?,
    )?;
    match item {
        Some(item) => Ok(item),
        None => Err(PyErr::from_value(
            py.import("my_files")?.call_method0("_gone")?,
        )),
    }
}

#[pyfunction]
fn personal_link_slot(lid: Value, ip: Value) -> Task {
    Task::new(move |io| async move {
        let (ids, ips) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("my_files")?;
            let ids = app.getattr("LINK_OPEN_IDS")?.cast_into::<PySet>()?;
            let ips = app.getattr("LINK_OPEN_IPS")?.cast_into::<PySet>()?;
            personal_open_slot(
                (ids.clone(), ips.clone()),
                lid.bind(py),
                ip.bind(py),
                app.getattr("LINK_OPENS_MAX")?.extract()?,
                py.import("chat_shares")?
                    .getattr("PUBLIC_HEADERS")?
                    .cast()?,
                &app.getattr("HTTPException")?,
            )?;
            Ok((ids.unbind(), ips.unbind()))
        })?;
        let done = io.emit(Python::attach(|py| py.None())).await;
        Python::attach(|py| {
            ids.bind(py).discard(&lid)?;
            ips.bind(py).discard(&ip)?;
            done?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn receive(
    stack: Value,
    session: Value,
    path: String,
    snapshot: Value,
    expected: Option<u64>,
) -> Task {
    Task::new(move |io| async move {
        let headers = Python::attach(|py| {
            personal_content_headers(session.bind(py), &path).map(Bound::unbind)
        })?;
        io.wait(|py| {
            let delay = py.import("my_files")?.getattr("LINK_DOWNLOAD_SEC")?;
            let timeout = py.import("asyncio")?.call_method1("timeout", (delay,))?;
            stack
                .bind(py)
                .call_method1("enter_async_context", (timeout,))
        })
        .await?;
        let response = io.wait(|py| {
            let target = py.import("types")?.call_method("SimpleNamespace",(),Some(&obj!(py,"id"=>session.getattr(py,"sid")?)))?;
            let url = py.import("mcp_sections")?.call_method1("endpoint",(&session,"/files/content"))?;
            let options = obj!(py,"keyless"=>true,"headers"=>headers,"timeout"=>py.import("mcp_client")?.getattr("TIMEOUT")?);
            let stream = py.import("upstream")?.call_method("stream",(target,"GET",url),Some(&options))?;
            stack.bind(py).call_method1("enter_async_context",(stream,))
        }).await?;
        io.wait(|py| {
            let app = py.import("my_files")?;
            let limits = (
                app.getattr("LINK_HASH_CHUNK")?.extract()?,
                app.getattr("LINK_DISK_RESERVE")?.extract()?,
            );
            let hooks = (
                py.import("state")?
                    .getattr("CFG")?
                    .getattr("tmp_dir")?
                    .unbind(),
                py.import("shutil")?.getattr("disk_usage")?.unbind(),
                py.import("audio")?.getattr("file_io")?.unbind(),
                app.getattr("_gone")?.unbind(),
            );
            let capture = personal_capture(response.bind(py), expected, snapshot, limits, hooks)?;
            py.import("studio_native")?
                .call_method1("execute", (capture,))
        })
        .await
    })
}

#[pyfunction]
fn personal_link_content(
    session: Value,
    path: String,
    snapshot: Value,
    expected: Option<u64>,
) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let stack = py.import("contextlib")?.call_method0("AsyncExitStack")?;
                py.import("studio_native")?.call_method1(
                    "within",
                    (
                        stack,
                        wrap_pyfunction!(receive, py)?,
                        session,
                        path,
                        snapshot,
                        expected,
                    ),
                )
            })
            .await;
        Python::attach(|py| match result {
            Err(err)
                if err.is_instance_of::<PyOSError>(py)
                    || err.is_instance_of::<PyValueError>(py)
                    || err.is_instance(py, &py.import("httpx")?.getattr("HTTPError")?)
                    || err.is_instance(py, &py.import("upstream")?.getattr("UpstreamRefused")?) =>
            {
                Err(PyErr::from_value(
                    py.import("my_files")?.call_method0("_gone")?,
                ))
            }
            other => other,
        })
    })
}

#[pyfunction]
pub(crate) fn personal_inspect_link(body: Value, request: Value, digest: Option<Value>) -> Task {
    Task::new(move |io| async move {
        let verified = io
            .wait(|py| {
                py.import("my_files")?
                    .call_method1("_verified", (&body, request))
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("my_files")?;
            let verified = verified.bind(py);
            let row = verified.get_item(0)?;
            let entries = verified.get_item(2)?;
            let headers = py.import("chat_shares")?.getattr("PUBLIC_HEADERS")?;
            let Some(digest) = digest else {
                let info = personal_download_card(&row, &verified.get_item(1)?, &entries)?;
                return app
                    .call_method("JSONResponse", (info,), Some(&obj!(py,"headers"=>headers)))
                    .map(Bound::unbind);
            };
            let response = app.call_method(
                "Response",
                (),
                Some(&obj!(py,"status_code"=>204,"headers"=>headers)),
            )?;
            let handlers = (
                digest.into_bound(py),
                py.import("security")?.getattr("encrypt")?,
                app.getattr("_gone")?,
                response,
            );
            let opened = personal_issue_cookie(
                &row,
                &entries,
                &body.bind(py).getattr("item")?,
                &app.getattr("COOKIE")?,
                &py.import("clock")?.call_method0("NOW")?,
                app.getattr("OPEN_SEC")?.extract()?,
                handlers,
            )?;
            let prefix = row.get_item("id")?.get_item(PySlice::new(py, 0, 8, 1))?;
            app.getattr("log")?
                .call_method1("info", ("ссылка на файл %s открыта", prefix))?;
            Ok(opened.unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(personal_links, m)?)?;
    m.add_function(wrap_pyfunction!(personal_revoke, m)?)?;
    m.add_function(wrap_pyfunction!(personal_source, m)?)?;
    m.add_function(wrap_pyfunction!(personal_link_slot, m)?)?;
    m.add_function(wrap_pyfunction!(personal_link_content, m)?)?;
    m.add_function(wrap_pyfunction!(personal_inspect_link, m)?)?;
    Ok(())
}
