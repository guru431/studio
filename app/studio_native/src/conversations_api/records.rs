//! Состав вложений, сообщения диалога и запись ответа.
use super::{Dict, List, db, uid};
use crate::dialog_assets::{asset_rows, dialog_version_groups};
use crate::dialog_delivery::dialog_message_batch;
use crate::dialog_inputs::{dialog_attachment_card, dialog_last_skill};
use crate::dialog_mutations::dialog_streams;
use crate::dialog_output::dialog_card;
use crate::dialog_queries_live::{
    dialog_message_files, dialog_messages_in_order, dialog_visible_list,
};
use crate::dialog_rows::message_parts;
use crate::dialog_state::{dialog_last_user, dialog_token_budget};
use crate::dialog_store::{dialog_finalize, dialog_invalidate_summary};
use crate::dialogs::message_view;
use crate::sqlite::Obj;
use crate::versions::{dialog_files_with, version_list};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn chat_set_budget<'py>(request: &Obj<'py>, body: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = request.py();
    let user = uid(request)?;
    py.import("operations")?.call_method1("check", (&user,))?;
    let tokens = body.getattr("tokens")?;
    dialog_token_budget(&db(py)?, &tokens, &user)?;
    Ok(obj!(py,"tokens"=>tokens))
}

/// Подключения MCP нужны только для первого шага с результатом.
#[pyfunction]
#[pyo3(signature=(uid,row,*,servers=None))]
fn chat_file_items<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    mut servers: Option<Obj<'py>>,
) -> PyResult<List<'py>> {
    let py = row.py();
    let id = row.get_item("id")?;
    let (attachments, stored, history) = asset_rows(&db(py)?, &id)?;
    let files = py.import("mcp_files")?;
    dialog_files_with(&attachments, &stored, id.extract()?, &history, |step| {
        if servers.as_ref().is_none_or(|s| s.is_none()) {
            servers = Some(files.call_method1("chat_result_servers", (uid, row))?);
        }
        let options = obj!(py, "servers"=>servers.as_ref());
        files
            .call_method("chat_result", (uid, row, step), Some(&options))?
            .call_method1("get", ("files",))
    })
}

#[pyfunction]
fn chat_session_versions<'py>(uid: &Obj<'py>, row: &Obj<'py>) -> PyResult<(List<'py>, bool)> {
    let py = uid.py();
    let limit = py
        .import("chat_info")?
        .getattr("CHANGES_LIMIT")?
        .extract()?;
    dialog_version_groups(&db(py)?, &row.get_item("id")?, uid, limit)
}

#[pyfunction]
fn chat_files_view<'py>(
    request: &Obj<'py>,
    chat_id: &Obj<'py>,
    changes: bool,
) -> PyResult<Dict<'py>> {
    let py = request.py();
    let user = uid(request)?;
    let chat = py.import("chat")?;
    let row = chat.call_method1("_chat_row", (&user, chat_id))?;
    if changes {
        let checked = chat.call_method1("unprotected", (row,))?;
        let (groups, truncated) = chat_session_versions(&user, &checked)?;
        version_list(&groups, truncated)
    } else {
        Ok(obj!(py,"items"=>chat_file_items(&user,&row,None)?))
    }
}

#[pyfunction]
fn chat_dialog_list<'py>(request: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = request.py();
    dialog_visible_list(
        &db(py)?,
        &uid(request)?,
        py.import("chat_projects")?.as_any(),
        py.import("clock")?.call_method0("NOW")?.extract()?,
        py.import("chat_pending")?
            .getattr("PENDING_TTL_SEC")?
            .extract()?,
        &py.import("chat_dialogs")?.getattr("_alive")?,
    )
}

#[pyfunction]
fn chat_dialog_card<'py>(row: &Obj<'py>) -> PyResult<Dict<'py>> {
    let mut project = row.get_item("project_id")?;
    if !project.is_truthy()? {
        project = row
            .py()
            .import("chat_projects")?
            .call_method1("inbox", (row.get_item("user_id")?,))?;
    }
    dialog_card(row, &project)
}

#[pyfunction]
#[pyo3(signature=(chat_id,page=None))]
fn chat_message_files<'py>(chat_id: &Obj<'py>, page: Option<Obj<'py>>) -> PyResult<Dict<'py>> {
    let py = chat_id.py();
    dialog_message_files(
        &db(py)?,
        chat_id,
        &page.unwrap_or_else(|| py.None().into_bound(py)),
    )
}

#[pyfunction]
#[pyo3(signature=(chat_id,variants=false))]
fn chat_messages_ordered<'py>(chat_id: &Obj<'py>, variants: bool) -> PyResult<List<'py>> {
    dialog_messages_in_order(&db(chat_id.py())?, chat_id, variants)
}

#[pyfunction]
fn chat_last_user<'py>(chat_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    dialog_last_user(&db(chat_id.py())?, chat_id)
}

#[pyfunction]
fn chat_last_skill<'py>(
    chat_id: &Obj<'py>,
    upto: &Obj<'py>,
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    dialog_last_skill(&db(chat_id.py())?, chat_id, upto)
}

#[pyfunction]
fn chat_touch_summary<'py>(
    chat_id: &Obj<'py>,
    created: &Obj<'py>,
    rowid: &Obj<'py>,
) -> PyResult<()> {
    dialog_invalidate_summary(&db(chat_id.py())?, chat_id, created, rowid)
}

#[pyfunction]
fn chat_active_streams<'py>(chat_id: &Obj<'py>) -> PyResult<List<'py>> {
    let py = chat_id.py();
    let none = py.None().into_bound(py);
    dialog_streams(
        py.import("chat_core")?.getattr("STREAMS")?.cast()?,
        chat_id,
        &none,
        &none,
        false,
    )
}

#[pyfunction]
#[pyo3(signature=(a, scans=None, sources=None, rescan=None, excerpts=None))]
fn chat_attachment_card<'py>(
    a: &Obj<'py>,
    scans: Option<Obj<'py>>,
    sources: Option<Obj<'py>>,
    rescan: Option<Obj<'py>>,
    excerpts: Option<Obj<'py>>,
) -> PyResult<Dict<'py>> {
    let py = a.py();
    let none = py.None().into_bound(py);
    dialog_attachment_card(
        &db(py)?,
        a,
        scans.as_ref().unwrap_or(&none),
        sources.as_ref().unwrap_or(&none),
        rescan.as_ref().unwrap_or(&none),
        excerpts.as_ref().unwrap_or(&none),
        &py.import("ocr")?.getattr("pending")?,
    )
}

#[pyfunction]
#[pyo3(signature=(row,atts,views=None,pending=None,*,file_step=None))]
fn chat_message_card<'py>(
    row: &Obj<'py>,
    atts: &Obj<'py>,
    views: Option<Obj<'py>>,
    pending: Option<Obj<'py>>,
    file_step: Option<Obj<'py>>,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    let app = py.import("chat_records")?;
    let none = py.None().into_bound(py);
    let task = app
        .getattr("STREAMS")?
        .call_method1("get", (row.get_item("id")?,))?;
    let (attachments, steps, live) = message_parts(
        row,
        atts,
        views.as_ref().unwrap_or(&none),
        &task,
        file_step.as_ref().unwrap_or(&none),
        &app.getattr("_attachment_out")?,
        &app.getattr("card")?.getattr("info")?,
    )?;
    message_view(
        row,
        &attachments,
        &steps,
        pending.as_ref().unwrap_or(&none),
        app.call_method1("_alive", (row,))?.is_truthy()?,
        live.as_ref().map_or(&none, |d| d.as_any()),
        app.getattr("SCAN_FAILED")?.extract()?,
    )
}

#[pyfunction]
fn chat_message_variants<'py>(
    rows: &List<'py>,
    atts: &Dict<'py>,
    views: &Dict<'py>,
    pending: &Obj<'py>,
    file_step: &Obj<'py>,
) -> PyResult<List<'py>> {
    let py = rows.py();
    let app = py.import("chat_dialogs")?;
    let settings = (
        app.getattr("clock")?.getattr("NOW")?,
        app.getattr("ALIVE_SEC")?.extract()?,
        app.getattr("SCAN_FAILED")?.extract()?,
        app.getattr("card")?.getattr("info")?,
    );
    dialog_message_batch(
        rows,
        atts,
        views,
        pending,
        file_step,
        app.getattr("STREAMS")?.cast()?,
        settings,
    )
}

#[allow(clippy::too_many_arguments)]
#[pyfunction]
#[pyo3(signature=(message_id,chat_id,content,status,reasoning=None,reasoning_sec=None,error=None,*,usage=None,gen_ms=None,total_ms=None,applied_parameters=None))]
fn chat_finalize_answer<'py>(
    message_id: &Obj<'py>,
    chat_id: &Obj<'py>,
    content: Obj<'py>,
    status: Obj<'py>,
    reasoning: Option<Obj<'py>>,
    reasoning_sec: Option<Obj<'py>>,
    error: Option<Obj<'py>>,
    usage: Option<Obj<'py>>,
    gen_ms: Option<Obj<'py>>,
    total_ms: Option<Obj<'py>>,
    applied_parameters: Option<Obj<'py>>,
) -> PyResult<bool> {
    let py = chat_id.py();
    let none = || py.None().into_bound(py);
    let answer = (content, status, error.unwrap_or_else(none));
    let thought = (
        reasoning.unwrap_or_else(none),
        reasoning_sec.unwrap_or_else(none),
    );
    let metrics = (
        usage.unwrap_or_else(none),
        gen_ms.unwrap_or_else(none),
        total_ms.unwrap_or_else(none),
        applied_parameters.unwrap_or_else(none),
    );
    dialog_finalize(
        &db(py)?,
        chat_id,
        message_id,
        answer,
        thought,
        metrics,
        &py.import("clock")?.getattr("NOW")?,
    )
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_set_budget, m)?)?;
    m.add_function(wrap_pyfunction!(chat_file_items, m)?)?;
    m.add_function(wrap_pyfunction!(chat_session_versions, m)?)?;
    m.add_function(wrap_pyfunction!(chat_files_view, m)?)?;
    m.add_function(wrap_pyfunction!(chat_dialog_list, m)?)?;
    m.add_function(wrap_pyfunction!(chat_dialog_card, m)?)?;
    m.add_function(wrap_pyfunction!(chat_message_files, m)?)?;
    m.add_function(wrap_pyfunction!(chat_messages_ordered, m)?)?;
    m.add_function(wrap_pyfunction!(chat_last_user, m)?)?;
    m.add_function(wrap_pyfunction!(chat_last_skill, m)?)?;
    m.add_function(wrap_pyfunction!(chat_touch_summary, m)?)?;
    m.add_function(wrap_pyfunction!(chat_active_streams, m)?)?;
    m.add_function(wrap_pyfunction!(chat_attachment_card, m)?)?;
    m.add_function(wrap_pyfunction!(chat_message_card, m)?)?;
    m.add_function(wrap_pyfunction!(chat_message_variants, m)?)?;
    m.add_function(wrap_pyfunction!(chat_finalize_answer, m)?)?;
    Ok(())
}
