//! Получение файлов владельца, сессии MCP и выдача предпросмотра.
use super::{Dict, db, uid};
use crate::async_task::{Task, Value};
use crate::dialog_queries::media_ordering;
use crate::media_ledger::studio_file_rows;
use crate::personal_delivery::personal_take_snapshot;
use crate::personal_flow::personal_local_preview;
use crate::personal_preview::personal_close_snapshots;
use crate::personal_requests::{
    personal_link_session, personal_live_link, personal_preview_item, personal_ticket_session,
    personal_utf8_preview,
};
use crate::project_documents::project_dialog_files;
use crate::sqlite::Obj;
use crate::storage::{local_files, local_kind, preview_kind, storage_path, stored_preview_kind};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Filters<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
#[pyo3(signature=(value,*,root=false))]
pub(super) fn personal_storage_path(value: &Obj<'_>, root: bool) -> PyResult<String> {
    let py = value.py();
    let app = py.import("my_files")?;
    match storage_path(value, root, app.getattr("PATH_MAX")?.extract()?) {
        Err(err) if err.is_instance_of::<PyValueError>(py) => Err(PyErr::from_value(
            app.getattr("mcp")?
                .call_method1("refused", ("Неверный путь", "invalid", 422))?,
        )),
        other => other,
    }
}

#[pyfunction]
fn personal_encoded_path(path: &str) -> String {
    crate::url_fields::url64(path.as_bytes())
}

#[pyfunction]
fn personal_session_scope(request: Value, sid: Value) -> Task {
    Task::new(move |io| async move {
        let pair = io
            .wait(|py| {
                let app = py.import("my_files")?;
                let user = uid(request.bind(py))?;
                let item = app.getattr("mcp")?.call_method1("row", (&user, sid))?;
                app.call_method1("_features", (item, user))
            })
            .await?;
        let session = Python::attach(|py| pair.bind(py).get_item(0).map(Bound::unbind))?;
        let result = io.emit(pair).await;
        io.wait(|py| session.bind(py).call_method0("close")).await?;
        result.map(|()| Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn personal_redeem_session<'py>(
    request: &Obj<'py>,
    sid: &Obj<'py>,
    encoded: &Obj<'py>,
) -> PyResult<Triple<'py>> {
    let py = request.py();
    let app = py.import("my_files")?;
    let mcp = app.getattr("mcp")?;
    let limits = (
        app.getattr("TICKET_MAX")?.extract()?,
        app.getattr("TICKET_SEC")?,
    );
    let checks = (
        app.getattr("security")?.getattr("decrypt")?,
        app.getattr("clock")?.getattr("NOW")?,
        mcp.getattr("row")?,
        app.getattr("mcp_sources")?.getattr("stamp")?,
    );
    let errors = (
        app.getattr("InvalidToken")?,
        py.get_type::<PyTypeError>(),
        py.get_type::<PyValueError>(),
        app.getattr("HTTPException")?,
    )
        .into_pyobject(py)?
        .into_any();
    personal_ticket_session(
        &uid(request)?,
        sid,
        encoded,
        limits,
        checks,
        &mcp.getattr("Session")?,
        (errors, app.getattr("_not_found")?),
    )
}

#[pyfunction]
fn personal_preview_kind(py: Python<'_>, path: &str) -> PyResult<String> {
    let app = py.import("my_files")?;
    preview_kind(
        path,
        app.getattr("PREVIEW_MEDIA")?.cast()?,
        &app.getattr("PREVIEW_TEXT")?,
    )
}

#[pyfunction]
fn personal_file_order(sort: &Obj<'_>, direction: &str) -> PyResult<(String, String, String)> {
    let columns = sort
        .py()
        .import("my_files")?
        .getattr("MEDIA_SORT_COLUMNS")?;
    let (key, order, after) = media_ordering(&columns, sort, direction)?;
    Ok((key, order, after.to_owned()))
}

#[pyfunction]
fn personal_studio_files<'py>(
    uid: &Obj<'py>,
    filters: Filters<'py>,
    limit: &Obj<'py>,
    sort: &Obj<'py>,
    direction: &str,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let app = py.import("my_files")?;
    let order = personal_file_order(sort, direction)?;
    match studio_file_rows(
        &db(py)?,
        &app.getattr("STUDIO_FILES")?,
        order,
        uid,
        limit,
        filters,
    )? {
        Some(rows) => Ok(rows),
        None => Err(PyErr::from_value(app.call_method0("_not_found")?)),
    }
}

#[pyfunction]
fn chat_project_file_list<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    cursor: Pair<'py>,
    options: (Obj<'py>, bool),
    sort: &Obj<'py>,
    direction: &str,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let app = py.import("chat_project_files")?;
    let sources = (
        app.getattr("ATTACHED_MEDIA")?.extract()?,
        app.getattr("PROTECTED_MEDIA")?.extract()?,
    );
    project_dialog_files(
        &db(py)?,
        uid,
        pid,
        sources,
        personal_file_order(sort, direction)?,
        cursor,
        options,
    )
}

#[pyfunction]
#[pyo3(signature=(uid,after,section="",*,sort="created",direction="desc"))]
fn personal_studio_entries<'py>(
    uid: &Obj<'py>,
    after: Obj<'py>,
    section: &str,
    sort: &str,
    direction: &str,
) -> PyResult<Dict<'py>> {
    let py = uid.py();
    let app = py.import("my_files")?;
    let page = app.getattr("STUDIO_PAGE")?.extract::<usize>()?;
    let limit = (page + 1).into_pyobject(py)?;
    let order = sort.into_pyobject(py)?;
    let filters = (
        "".into_pyobject(py)?.into_any(),
        after,
        section.into_pyobject(py)?.into_any(),
        py.None().into_bound(py),
    );
    let rows = personal_studio_files(uid, filters, &limit, &order, direction)?;
    let route = app
        .getattr("STUDIO_DELETE_ROUTES")?
        .call_method1("get", (section,))?;
    local_files(
        rows.cast()?,
        route.extract()?,
        page,
        app.getattr("SPEECH_TITLE_CHARS")?.extract()?,
        app.getattr("PREVIEW_MEDIA")?.cast()?,
        &app.getattr("PREVIEW_TEXT")?,
    )
}

#[pyfunction]
fn personal_local_kind(py: Python<'_>, name: &str, mime: &str) -> PyResult<String> {
    let app = py.import("my_files")?;
    local_kind(
        name,
        mime,
        app.getattr("PREVIEW_MEDIA")?.cast()?,
        &app.getattr("PREVIEW_TEXT")?,
    )
}

#[pyfunction]
fn personal_stored_kind(py: Python<'_>, name: &str, mime: &str) -> PyResult<String> {
    let app = py.import("my_files")?;
    stored_preview_kind(
        name,
        mime,
        app.getattr("PREVIEW_MEDIA")?.cast()?,
        &app.getattr("PREVIEW_TEXT")?,
    )
}

#[pyfunction]
fn personal_web_response<'py>(document: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = document.py();
    let app = py.import("my_files")?;
    let headers = obj!(py, "Content-Security-Policy"=>app.getattr("WEB_PREVIEW_CSP")?,"Referrer-Policy"=>"no-referrer",
        "Cache-Control"=>"no-store","X-Content-Type-Options"=>"nosniff");
    app.call_method(
        "Response",
        (document,),
        Some(&obj!(py,"media_type"=>"text/html","headers"=>headers)),
    )
}

#[pyfunction]
fn personal_studio_preview(request: &Obj<'_>, mid: Value) -> PyResult<Task> {
    let py = request.py();
    let app = py.import("my_files")?;
    let user = uid(request)?.extract()?;
    let name = personal_preview_item(
        user,
        mid.bind(py),
        &app.getattr("ID_RE")?,
        &app.getattr("studio_files")?,
        &app.getattr("_not_found")?,
    )?;
    personal_local_preview(py, user, mid, name.unbind(), (py.None(), py.None()))
}

#[pyfunction]
fn personal_preview_bytes(uid: Value, mid: Value, limit: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("my_files")?;
            let path = app.getattr("media")?.call_method1("path", (uid, mid))?;
            let read = app.getattr("core")?.getattr("personal_read_preview")?;
            app.getattr("asyncio")?.call_method1(
                "to_thread",
                (
                    read,
                    path,
                    limit,
                    app.getattr("_not_found")?,
                    app.getattr("mcp")?.getattr("refused")?,
                ),
            )
        })
        .await
    })
}

#[pyfunction]
fn personal_local_source(uid: Value, mid: Value) -> Task {
    Task::new(move |io| async move {
        let content = io
            .wait(|py| {
                let app = py.import("my_files")?;
                let limit = app.getattr("media")?.getattr("WEB_PREVIEW_MAX")?;
                app.call_method1("_preview_bytes", (uid, mid, limit))
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("my_files")?;
            let text = personal_utf8_preview(
                content.bind(py).extract()?,
                &app.getattr("mcp")?.getattr("refused")?,
            )?;
            let options = obj!(py,"headers"=>obj!(py,"Cache-Control"=>"no-store"));
            app.call_method("JSONResponse", (obj!(py,"text"=>text),), Some(&options))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn personal_unseal<'py>(value: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = value.py();
    let app = py.import("my_files")?;
    match value
        .call_method0("encode")
        .and_then(|bytes| app.getattr("security")?.call_method1("decrypt", (bytes,)))
    {
        Err(err)
            if err.is_instance_of::<PyValueError>(py)
                || err.is_instance(py, &app.getattr("InvalidToken")?) =>
        {
            Ok(None)
        }
        result => result.map(Some),
    }
}

#[pyfunction]
fn personal_ip_digest<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    let app = request.py().import("my_files")?;
    let ip = app.getattr("auth")?.call_method1("client_ip", (request,))?;
    app.getattr("security")?.call_method1("digest", (ip,))
}

#[pyfunction]
fn personal_resolve_session<'py>(row: &Obj<'py>) -> PyResult<Triple<'py>> {
    let app = row.py().import("my_files")?;
    personal_link_session(
        row,
        &app.getattr("_link_source")?,
        &app.getattr("_plain")?,
        &app.getattr("mcp_sources")?.getattr("stamp")?,
        &app.getattr("mcp")?.getattr("Session")?,
        &app.getattr("_gone")?,
    )
}

#[pyfunction]
fn personal_require_link<'py>(lid: &Obj<'py>, session: &Obj<'py>) -> PyResult<()> {
    let py = lid.py();
    let app = py.import("my_files")?;
    personal_live_link(
        &db(py)?,
        lid,
        session,
        &app.getattr("clock")?.getattr("NOW")?,
        &app.getattr("_link_source")?,
        &app.getattr("_gone")?,
    )
}

#[pyfunction]
fn personal_drop_snapshot(key: &Obj<'_>) -> PyResult<()> {
    let app = key.py().import("my_files")?;
    personal_take_snapshot(app.getattr("LINK_SNAPSHOTS")?.cast()?, key, true)?;
    Ok(())
}

#[pyfunction]
fn personal_clear_snapshots(py: Python<'_>) -> PyResult<()> {
    personal_close_snapshots(py.import("my_files")?.getattr("LINK_SNAPSHOTS")?.cast()?)
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(personal_storage_path, m)?)?;
    m.add_function(wrap_pyfunction!(personal_encoded_path, m)?)?;
    m.add_function(wrap_pyfunction!(personal_session_scope, m)?)?;
    m.add_function(wrap_pyfunction!(personal_redeem_session, m)?)?;
    m.add_function(wrap_pyfunction!(personal_preview_kind, m)?)?;
    m.add_function(wrap_pyfunction!(personal_file_order, m)?)?;
    m.add_function(wrap_pyfunction!(personal_studio_files, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_file_list, m)?)?;
    m.add_function(wrap_pyfunction!(personal_studio_entries, m)?)?;
    m.add_function(wrap_pyfunction!(personal_local_kind, m)?)?;
    m.add_function(wrap_pyfunction!(personal_stored_kind, m)?)?;
    m.add_function(wrap_pyfunction!(personal_web_response, m)?)?;
    m.add_function(wrap_pyfunction!(personal_studio_preview, m)?)?;
    m.add_function(wrap_pyfunction!(personal_preview_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(personal_local_source, m)?)?;
    m.add_function(wrap_pyfunction!(personal_unseal, m)?)?;
    m.add_function(wrap_pyfunction!(personal_ip_digest, m)?)?;
    m.add_function(wrap_pyfunction!(personal_resolve_session, m)?)?;
    m.add_function(wrap_pyfunction!(personal_require_link, m)?)?;
    m.add_function(wrap_pyfunction!(personal_drop_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(personal_clear_snapshots, m)?)?;
    Ok(())
}
