//! Составление истории в ядре, аргументы карточек и обработка материалов.
use super::{Dict, List, or_none};
use crate::async_task::Task;
use crate::conversation_flows::mutations::chat_cancel_streams;
use crate::conversation_services::memory::chat_memory_context;
use crate::conversation_services::pending::{
    chat_notify_pending, chat_pending_content, chat_pending_step,
};
use crate::conversation_services::planning::{
    chat_answer_files, chat_document_text, chat_history_input, chat_prompt_base, chat_scan_queue,
};
use crate::conversation_services::tools::{chat_table_json, chat_table_review};
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::collections::HashSet;

#[pyfunction]
fn chat_stop_all(py: Python<'_>) -> PyResult<Task> {
    let active = py
        .import("chat_context")?
        .getattr("STREAMS")?
        .cast_into::<PyDict>()?;
    Ok(chat_cancel_streams(
        active.values().into_any().unbind(),
        true,
    ))
}

#[pyfunction]
#[pyo3(signature=(status,reasoning_sec,metrics=None))]
fn chat_ended_with<'py>(
    status: &str,
    reasoning_sec: &Obj<'py>,
    metrics: Option<&Dict<'py>>,
) -> PyResult<Dict<'py>> {
    crate::streaming::chat_done(status, reasoning_sec, metrics)
}

#[pyfunction]
#[pyo3(signature=(user_id,chat_id,atts,target=None,edit=None))]
fn chat_scan_list<'py>(
    user_id: &Obj<'py>,
    chat_id: &Obj<'py>,
    atts: &Obj<'py>,
    target: Option<Obj<'py>>,
    edit: Option<Obj<'py>>,
) -> PyResult<Obj<'py>> {
    let py = user_id.py();
    chat_scan_queue(
        user_id,
        chat_id,
        atts,
        &or_none(py, target),
        &or_none(py, edit),
    )
}

#[pyfunction]
fn chat_format_document(a: &Obj<'_>, cut: Option<&str>) -> PyResult<String> {
    chat_document_text(a, cut)
}

#[pyfunction]
fn chat_compose<'py>(
    chat_id: &Obj<'py>,
    upto: &Obj<'py>,
    model: Option<&str>,
    max_images: i64,
    excerpts: Option<Dict<'py>>,
    replacement: Option<(String, List<'py>)>,
    ids: Option<&List<'py>>,
) -> PyResult<List<'py>> {
    let history = chat_history_input(chat_id, upto, model, max_images)?;
    history.compose(chat_id.py(), replacement, excerpts, ids)
}

#[pyfunction]
fn chat_waiting_step<'py>(kind: &str, view: &Obj<'py>) -> PyResult<Dict<'py>> {
    chat_pending_step(kind, view, None, &view.py().None().into_bound(view.py()))
}

#[pyfunction]
#[pyo3(signature=(row,column="payload"))]
fn chat_pending_payload<'py>(row: &Obj<'py>, column: &str) -> PyResult<Option<Obj<'py>>> {
    chat_pending_content(row, column)
}

#[pyfunction]
fn chat_resume_step<'py>(
    kind: &str,
    action: &str,
    answer: &Obj<'py>,
    view: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    chat_pending_step(kind, view, Some(action), answer)
}

#[pyfunction]
fn chat_pending_notify(user_id: &Obj<'_>, chat_id: &Obj<'_>) -> PyResult<()> {
    chat_notify_pending(user_id, chat_id)
}

#[pyfunction]
fn chat_answer_step<'py>(view: &Obj<'py>, action: &str, answer: &Obj<'py>) -> PyResult<Dict<'py>> {
    chat_pending_step("ask", view, Some(action), answer)
}

#[pyfunction]
fn chat_skill_view<'py>(row: &Obj<'py>) -> PyResult<Option<Dict<'py>>> {
    crate::dialogs::skill_mark(&row.get_item("skill")?)
}

#[pyfunction]
#[pyo3(signature=(summary,seed,turns,limit,documents,opening=""))]
fn chat_retain_excerpts(
    summary: &str,
    seed: &str,
    turns: &Obj<'_>,
    limit: usize,
    documents: HashSet<String>,
    opening: &str,
) -> PyResult<String> {
    crate::handoff::retain(summary, seed, turns, limit, documents, opening)
}

#[pyfunction]
#[pyo3(signature=(answer,requested=""))]
fn chat_collect_files(
    py: Python<'_>,
    answer: &str,
    requested: &str,
) -> PyResult<Vec<(String, &'static str, Vec<u8>)>> {
    chat_answer_files(py, answer, requested)
}

#[pyfunction]
#[pyo3(signature=(user_id,conn,role_row,project_id=None))]
fn chat_base_prompt<'py>(
    user_id: &Obj<'py>,
    conn: Obj<'py>,
    role_row: Obj<'py>,
    project_id: Option<Obj<'py>>,
) -> PyResult<String> {
    chat_prompt_base(user_id, conn, role_row, or_none(user_id.py(), project_id))
}

#[pyfunction]
#[pyo3(signature=(user_id,project_id=None))]
fn chat_prompt_memory<'py>(user_id: &Obj<'py>, project_id: Option<Obj<'py>>) -> PyResult<String> {
    chat_memory_context(user_id, &or_none(user_id.py(), project_id))
}

#[pyfunction]
#[pyo3(signature=(text,delimiter,column,groups,r#where,subtract=None))]
fn chat_sheet_subtotal<'py>(
    text: &str,
    delimiter: char,
    column: &Obj<'py>,
    groups: &Obj<'py>,
    r#where: &Obj<'py>,
    subtract: Option<Obj<'py>>,
) -> PyResult<Dict<'py>> {
    let py = column.py();
    let limit = py
        .import("csv")?
        .call_method0("field_size_limit")?
        .extract()?;
    crate::chat_sheet::chat_subtotal(
        text,
        delimiter,
        column,
        groups,
        r#where,
        &or_none(py, subtract),
        limit,
    )
}

#[pyfunction]
#[pyo3(signature=(text,field,line=1))]
fn chat_sheet_json<'py>(
    py: Python<'py>,
    text: &str,
    field: &str,
    line: usize,
) -> PyResult<Obj<'py>> {
    chat_table_json(py, text, field, line)
}

#[pyfunction]
fn chat_table_audit<'py>(
    source: &str,
    corrections: &str,
    key: &str,
    column: &str,
    group: &str,
    r#where: &Dict<'py>,
    model: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    chat_table_review((source, corrections), (key, column, group), r#where, model)
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_stop_all, m)?)?;
    m.add_function(wrap_pyfunction!(chat_ended_with, m)?)?;
    m.add_function(wrap_pyfunction!(chat_scan_list, m)?)?;
    m.add_function(wrap_pyfunction!(chat_format_document, m)?)?;
    m.add_function(wrap_pyfunction!(chat_compose, m)?)?;
    m.add_function(wrap_pyfunction!(chat_waiting_step, m)?)?;
    m.add_function(wrap_pyfunction!(chat_pending_payload, m)?)?;
    m.add_function(wrap_pyfunction!(chat_resume_step, m)?)?;
    m.add_function(wrap_pyfunction!(chat_pending_notify, m)?)?;
    m.add_function(wrap_pyfunction!(chat_answer_step, m)?)?;
    m.add_function(wrap_pyfunction!(chat_skill_view, m)?)?;
    m.add_function(wrap_pyfunction!(chat_retain_excerpts, m)?)?;
    m.add_function(wrap_pyfunction!(chat_collect_files, m)?)?;
    m.add_function(wrap_pyfunction!(chat_base_prompt, m)?)?;
    m.add_function(wrap_pyfunction!(chat_prompt_memory, m)?)?;
    m.add_function(wrap_pyfunction!(chat_sheet_subtotal, m)?)?;
    m.add_function(wrap_pyfunction!(chat_sheet_json, m)?)?;
    m.add_function(wrap_pyfunction!(chat_table_audit, m)?)?;
    Ok(())
}
