//! Права на вложения, старые результаты и предел загрузки для хода.
use super::{Dict, List, Obj, Task, Value, db};
use crate::integration_flows::mcp_catalog_limit;
use crate::mcp_file_bridge::{
    mcp_chat_servers, mcp_copy_source, mcp_file_allowed, mcp_file_candidates, mcp_file_permissions,
    mcp_media_targets, mcp_step_files,
};
use crate::mcp_file_queue::mcp_sync;
use crate::source_exchange::mcp_upload_issue;
use pyo3::prelude::*;
use pyo3::types::PyTuple;

#[pyfunction]
fn mcp_consent_state<'py>(uid: &Obj<'py>, row: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = uid.py();
    let app = py.import("mcp_files")?;
    mcp_file_permissions(
        uid,
        app.call_method1("_consent", (row,))?.cast()?,
        app.getattr("REFUSED")?.extract()?,
        &py.import("mcp_client")?.getattr("servers")?,
        &py.import("mcp_sources")?.getattr("stamp")?,
    )
}

#[pyfunction]
fn mcp_upload_candidates<'py>(task: &Obj<'py>) -> PyResult<List<'py>> {
    let py = task.py();
    let chat = py.import("chat")?;
    let limit = py.import("mcp_files")?.getattr("PER_TURN")?.extract()?;
    mcp_file_candidates(
        &db(py)?,
        task,
        limit,
        &chat.getattr("_messages")?,
        &chat.getattr("_refused_turns")?,
    )
}

#[pyfunction]
fn mcp_upload_blocked<'py>(item: &Obj<'py>, tool: &Obj<'py>, row: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = item.py();
    let app = py.import("mcp_files")?;
    let mcp = py.import("mcp_client")?;
    let checks = (
        py.import("mcp_sources")?.into_any(),
        py.import("cleaner_route")?.getattr("web_only")?,
        mcp.getattr("Tools")?.getattr("_offered")?,
    );
    let errors = (
        mcp.getattr("WEB_OFF")?,
        app.getattr("CLEANER")?,
        app.getattr("CONFIRM")?,
    );
    mcp_upload_issue(item, tool, row, checks, errors)
}

#[pyfunction]
#[pyo3(signature=(task, sid, stamp, *tools, file=None))]
fn mcp_upload_allowed<'py>(
    task: &Obj<'py>,
    sid: &Obj<'py>,
    stamp: &Obj<'py>,
    tools: Bound<'py, PyTuple>,
    file: Option<Obj<'py>>,
) -> PyResult<bool> {
    let py = task.py();
    let app = py.import("mcp_files")?;
    let item = match py
        .import("mcp_client")?
        .call_method1("row", (task.getattr("user_id")?, sid))
    {
        Err(err) if err.matches(py, &app.getattr("HTTPException")?)? => return Ok(false),
        result => result?,
    };
    let checks = (
        py.import("cleaner_route")?.into_any(),
        py.import("protected_policy")?.into_any(),
        py.import("mcp_sources")?.into_any(),
        app.getattr("_consent")?,
        py.import("access")?.getattr("tool_allowed")?,
        app.getattr("_blocked")?,
    );
    let transfer = (
        tools.into_any(),
        file.unwrap_or_else(|| py.None().into_bound(py)),
    );
    mcp_file_allowed(&db(py)?, task, sid, stamp, &item, transfer, checks)
}

#[pyfunction]
fn mcp_sync_attachments(py: Python<'_>, task: Value, servers: Value) -> PyResult<Task> {
    let app = py.import("mcp_files")?;
    let lookups = (
        app.getattr("limit_of")?,
        py.import("cleaner_route")?.getattr("dialog_routed")?,
        app.getattr("_candidates")?,
        app.getattr("_consent")?,
    );
    let limits = (
        app.getattr("UPLOAD_TTL_SEC")?.extract()?,
        app.getattr("SYNC_BYTES")?.extract()?,
        app.getattr("SYNC_SEC")?.extract()?,
    );
    mcp_sync(task, servers, lookups, limits)
}

#[pyfunction]
#[pyo3(signature=(uid, row, step, *, servers=None, with_previews=false))]
fn mcp_chat_result<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    step: &Dict<'py>,
    servers: Option<Obj<'py>>,
    with_previews: bool,
) -> PyResult<Dict<'py>> {
    let py = uid.py();
    let app = py.import("mcp_files")?;
    let preview = if with_previews {
        py.import("my_files")?.getattr("stored_preview_kind")?
    } else {
        py.None().into_bound(py)
    };
    let handlers = (
        app.getattr("chat_result_servers")?,
        py.import("access")?.getattr("tool_allowed")?,
        py.import("mcp_sources")?.getattr("stamp")?,
    );
    let servers = servers.unwrap_or_else(|| py.None().into_bound(py));
    mcp_step_files(
        uid,
        row,
        step,
        &servers,
        &preview,
        app.getattr("DOCUMENT_TOOLS")?.cast()?,
        handlers,
    )
}

#[pyfunction]
fn mcp_chat_result_servers<'py>(uid: &Obj<'py>, row: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = uid.py();
    mcp_chat_servers(
        uid,
        row,
        &py.import("chat")?.getattr("_chat_connection")?,
        &py.import("mcp_sources")?.getattr("dialog_servers")?,
        &py.import("mcp_client")?.getattr("servers")?,
    )
}

#[pyfunction]
fn mcp_copy_server<'py>(task: &Obj<'py>, step: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = task.py();
    mcp_copy_source(
        task,
        step,
        &py.import("access")?.getattr("tool_allowed")?,
        &py.import("chat")?.getattr("_chat_row")?,
        &py.import("mcp_client")?.getattr("row")?,
        &py.import("mcp_sources")?.getattr("stamp")?,
    )
}

#[pyfunction]
fn mcp_chat_upload_limit(py: Python<'_>, uid: Value, row: Value) -> PyResult<Task> {
    let app = py.import("mcp_files")?;
    let checks = (
        py.import("mcp_sources")?.into_any(),
        py.import("mcp_client")?.getattr("row")?,
        app.getattr("HTTPException")?,
        py.import("protected_policy")?
            .getattr("mcp_model_trusted")?,
        py.import("access")?.getattr("tool_allowed")?,
    );
    let items = mcp_media_targets(
        uid.bind(py),
        row.bind(py),
        &py.import("chat")?.getattr("_chat_connection")?,
        &app.getattr("UPLOAD")?,
        checks,
    )?;
    Ok(mcp_catalog_limit(uid, row, items.into_any().unbind()))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_consent_state, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_upload_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_upload_blocked, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_upload_allowed, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_sync_attachments, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_result, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_result_servers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_copy_server, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_upload_limit, m)?)
}
