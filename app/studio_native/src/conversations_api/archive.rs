//! Показ состава, выбор страниц и выдача архива с повторной проверкой доступа.
use super::{Dict, List, db};
use crate::activity_queries::takeout_filenames;
use crate::archive_pages::{ArchivePages, archive_summary};
use crate::archive_store::{archive_chat, archive_settings};
use crate::archive_stream::archive_pack;
use crate::async_task::{Task, Value};
use crate::conversation_flows::delivery::chat_archive_stream;
use crate::conversation_flows::exports::chat_export_prepare;
use crate::conversation_services::printing::chat_export_check;
use crate::owner_lists::export_media_rows;
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PySet};

#[pyfunction]
fn history_media_rows<'py>(
    py: Python<'py>,
    user_id: Obj<'py>,
    sections: Vec<String>,
) -> PyResult<List<'py>> {
    let app = py.import("takeout")?;
    export_media_rows(
        &db(py)?,
        &user_id,
        sections,
        app.getattr("REFS")?.cast()?,
        app.getattr("MORE_REFS")?.cast()?,
        app.getattr("chat_project_files")?
            .getattr("PROTECTED_MEDIA")?
            .extract()?,
    )
}

#[pyfunction]
fn history_file_names<'py>(rows: &List<'py>) -> PyResult<Dict<'py>> {
    let py = rows.py();
    takeout_filenames(
        rows,
        py.import("media")?.getattr("EXT")?.cast()?,
        PyDict::new(py),
    )
}

#[pyfunction]
fn history_settings(py: Python<'_>, user_id: i64) -> PyResult<Option<Dict<'_>>> {
    archive_settings(
        &db(py)?,
        user_id,
        &py.import("memory")?.getattr("list_for")?,
    )
}

#[pyfunction]
fn history_chat<'py>(
    user_id: i64,
    chat_id: &Obj<'py>,
    files: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let py = chat_id.py();
    archive_chat(
        &db(py)?,
        user_id,
        chat_id,
        files,
        &py.import("chat_project_files")?
            .getattr("protected_media")?,
    )
}

#[pyfunction]
fn history_pages(py: Python<'_>, table: String, user_id: Value) -> PyResult<ArchivePages> {
    let app = py.import("takeout")?;
    let mut live = if app.getattr("trash")?.getattr("TABLES")?.contains(&table)? {
        app.getattr("LIVE")?.extract::<String>()?
    } else {
        String::new()
    };
    let rules = app
        .getattr("_LIVE_MCP_RECORDS")?
        .call_method1("get", (&table, ""))?;
    live.push_str(rules.extract()?);
    Ok(ArchivePages::new(
        db(py)?.unbind(),
        user_id,
        table,
        Some(live),
        app.getattr("PAGE")?.extract()?,
    ))
}

#[pyfunction]
fn history_gallery_pages(py: Python<'_>, uid: Value, query: String) -> PyResult<ArchivePages> {
    let page = py.import("takeout")?.getattr("PAGE")?.extract()?;
    Ok(ArchivePages::new(db(py)?.unbind(), uid, query, None, page))
}

#[pyfunction]
fn history_export_summary<'py>(user_id: i64, selected: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = selected.py();
    let app = py.import("takeout")?;
    let trash = app.getattr("trash")?;
    let registry = (
        app.getattr("TABLES")?.cast_into()?,
        trash.getattr("TABLES")?,
        app.getattr("_LIVE_MCP_RECORDS")?.cast_into()?,
        app.getattr("MCP_GALLERIES")?.cast_into()?,
    );
    archive_summary(
        &db(py)?,
        user_id,
        selected,
        registry,
        &trash.getattr("storage")?,
        &app.getattr("SECTIONS")?,
        &app.getattr("_chat_projects")?,
    )
}

#[pyfunction]
fn history_json<'py>(value: &Obj<'py>) -> PyResult<Bound<'py, PyBytes>> {
    crate::agent_json::json_bytes(value, false, false, Some(1), true)
}

#[pyfunction]
fn history_pack<'py>(value: &Obj<'py>) -> PyResult<(Obj<'py>, u32, Option<String>)> {
    archive_pack(value, &value.py().import("takeout")?.getattr("_json")?)
}

#[pyfunction]
fn history_release(user_id: &Obj<'_>, mark: &Obj<'_>) -> PyResult<()> {
    let running = user_id
        .py()
        .import("takeout")?
        .getattr("RUNNING")?
        .cast_into::<PyDict>()?;
    if running
        .get_item(user_id)?
        .is_some_and(|active| active.is(mark))
    {
        running.del_item(user_id)?;
    }
    Ok(())
}

// Ожидание нужно создать заново после рендеринга. Для выделения в агентском
// чате проверка выполняется и до, и после получения файла.
#[pyfunction]
fn internal_export_check(
    py: Python<'_>,
    request: Value,
    chat: Value,
    agent: Option<(Value, Value)>,
) -> PyResult<Obj<'_>> {
    let operation = chat_export_check(request, chat, agent);
    py.import("studio_native")?
        .call_method1("execute", (operation,))
}

#[pyfunction]
fn chat_export_request(
    py: Python<'_>,
    chat: Value,
    agent: Option<(Value, Value)>,
    body: Value,
    request: Value,
) -> PyResult<Task> {
    let source = agent.as_ref().map(|(aid, pid)| (aid, pid));
    let check = py.import("functools")?.call_method1(
        "partial",
        (
            wrap_pyfunction!(internal_export_check, py)?,
            &request,
            &chat,
            source,
        ),
    )?;
    Ok(chat_export_prepare(
        chat,
        agent,
        body,
        request,
        check.unbind(),
    ))
}

#[allow(clippy::too_many_arguments)]
#[pyfunction]
fn chat_archive_request(
    py: Python<'_>,
    uid: Value,
    chat_id: Value,
    text: Value,
    local: Py<PyList>,
    results: Py<PyList>,
    mark: Value,
    digest: Value,
) -> PyResult<Task> {
    let check = py.import("lock_policy")?.getattr("stream_live")?;
    let sections = PySet::new(py, ["chat"])?;
    let live = py.import("functools")?.call_method(
        "partial",
        (check, digest, &uid, sections),
        Some(&obj!(py,"chat_id"=>&chat_id)),
    )?;
    Ok(chat_archive_stream(
        uid,
        chat_id,
        text,
        local,
        results,
        mark,
        live.unbind(),
    ))
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(history_media_rows, m)?)?;
    m.add_function(wrap_pyfunction!(history_file_names, m)?)?;
    m.add_function(wrap_pyfunction!(history_settings, m)?)?;
    m.add_function(wrap_pyfunction!(history_chat, m)?)?;
    m.add_function(wrap_pyfunction!(history_pages, m)?)?;
    m.add_function(wrap_pyfunction!(history_gallery_pages, m)?)?;
    m.add_function(wrap_pyfunction!(history_export_summary, m)?)?;
    m.add_function(wrap_pyfunction!(history_json, m)?)?;
    m.add_function(wrap_pyfunction!(history_pack, m)?)?;
    m.add_function(wrap_pyfunction!(history_release, m)?)?;
    m.add_function(wrap_pyfunction!(chat_export_request, m)?)?;
    m.add_function(wrap_pyfunction!(chat_archive_request, m)?)?;
    Ok(())
}
