//! Переходы между сообщениями, проверки прямого ответа и файлов.
use super::{Dict, List, db, or_none, uid};
use crate::async_task::{Task, Value};
use crate::chat_cleaner::chat_cleaner_messages;
use crate::chat_delivery::chat_put_answer;
use crate::conversation_flows::replies::chat_finish_answer;
use crate::conversation_services::context::{chat_admit_target, chat_check_web, chat_estimate};
use crate::conversation_services::history::{chat_draft_copies, chat_fork_base, chat_open_uploads};
use crate::conversation_services::planning::{chat_can_summarize, chat_current, chat_plan_summary};
use crate::conversation_services::turns::chat_turn_receipt;
use crate::dialog_admission::chat_source_chunk;
use crate::dialog_assets::dialog_prior_summary;
use crate::dialog_copies::dialog_branch;
use crate::dialog_delivery::chat_browser_alive;
use crate::dialog_library::ProjectWalk;
use crate::dialog_messages::dialog_request_text;
use crate::dialog_queries_live::dialog_personal_project;
use crate::dialog_state::dialog_seen;
use crate::dialog_streaming::dialog_session_open;
use crate::dialog_summary_flow::dialog_fork_cleaner;
use crate::dialog_uploads::chat_upload_retry;
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PySet, PyTuple};
use std::collections::HashSet;

#[pyfunction]
fn chat_tool_project<'py>(task: &Obj<'py>) -> PyResult<Obj<'py>> {
    dialog_personal_project(&db(task.py())?, task)
}

#[pyfunction]
#[pyo3(signature=(uid,pid,parent=None,prefix=""))]
fn chat_tool_entries(
    py: Python<'_>,
    uid: Value,
    pid: Value,
    parent: Option<Value>,
    prefix: &str,
) -> PyResult<ProjectWalk> {
    ProjectWalk::project(
        py,
        uid,
        pid,
        parent.unwrap_or_else(|| py.None()),
        prefix.into_pyobject(py)?.into_any().unbind(),
    )
}

#[pyfunction]
fn chat_tool_selected<'py>(task: &Obj<'py>, pid: Value, paths: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = task.py();
    let entries = chat_tool_entries(py, task.getattr("user_id")?.unbind(), pid, None, "")?;
    let limit = py.import("documents")?.getattr("DOC_MAX")?.extract()?;
    crate::project_files::selected_files(Bound::new(py, entries)?.as_any(), paths, limit)
}

#[pyfunction]
fn chat_request_text<'py>(task: &Obj<'py>) -> PyResult<Obj<'py>> {
    dialog_request_text(&db(task.py())?, task)
}

#[pyfunction]
fn chat_requested_formats(task: &Obj<'_>) -> PyResult<HashSet<&'static str>> {
    Ok(crate::document_request::document_formats(
        chat_request_text(task)?.extract()?,
    ))
}

#[pyfunction]
fn chat_reply_docx<'py>(markdown: &str, title: &Obj<'py>) -> PyResult<Obj<'py>> {
    crate::reply_export::reply_document_word(
        markdown,
        title,
        &title.py().import("chat_documents")?.getattr("PARSER")?,
    )
}

#[pyfunction]
#[pyo3(signature=(uid,message_id,expected=None))]
fn chat_branch_uploads<'py>(
    uid: &Obj<'py>,
    message_id: &Obj<'py>,
    expected: Option<Obj<'py>>,
) -> PyResult<Obj<'py>> {
    chat_draft_copies(uid, message_id, &or_none(uid.py(), expected))
}

#[pyfunction]
#[pyo3(signature=(uid,row,*,title=None))]
fn chat_branch_start<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    title: Option<Obj<'py>>,
) -> PyResult<Obj<'py>> {
    chat_fork_base(uid, row, &or_none(uid.py(), title))
}

#[pyfunction]
fn chat_branch_cleaner(uid: &Obj<'_>, conn_id: &Obj<'_>) -> PyResult<bool> {
    let app = uid.py().import("chat_fork")?;
    dialog_fork_cleaner(
        uid,
        conn_id,
        &app.getattr("connections")?.getattr("get")?,
        &app.getattr("HTTPException")?,
    )
}

#[pyfunction]
fn chat_branch_request<'py>(
    request: &Obj<'py>,
    chat: &Obj<'py>,
    message: &Obj<'py>,
    attachments: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    dialog_branch(
        &db(request.py())?,
        &uid(request)?,
        chat,
        message,
        attachments,
    )
}

#[pyfunction]
fn chat_mapped_marks<'py>(row: &Obj<'py>) -> PyResult<Dict<'py>> {
    crate::response::dialog_marks(row, &row.py().import("chat")?.getattr("_alive")?)
}

#[pyfunction]
fn chat_mark_seen<'py>(request: &Obj<'py>, chat_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    let user = uid(request)?;
    let app = py.import("chat_list")?;
    app.getattr("chat")?
        .call_method1("_chat_row", (&user, chat_id))?;
    dialog_seen(
        &db(py)?,
        &app.getattr("clock")?.call_method0("NOW")?,
        chat_id,
        &user,
    )?;
    app.call_method("Response", (), Some(&obj!(py,"status_code"=>204)))
}

#[pyfunction]
fn chat_session_open(digest: &Obj<'_>) -> PyResult<bool> {
    let py = digest.py();
    dialog_session_open(
        &db(py)?,
        digest,
        &py.import("clock")?.getattr("NOW")?,
        &py.import("lock_policy")?.getattr("locked")?,
    )
}

#[pyfunction]
fn chat_repeat_scan<'py>(request: &Obj<'py>, att_id: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = request.py();
    chat_upload_retry(
        &db(py)?,
        uid(request)?.extract()?,
        att_id,
        py.import("ocr")?.as_any(),
        &py.import("chat_uploads")?.getattr("_gone")?,
    )
}

#[pyfunction]
fn chat_start_sweeper(py: Python<'_>) -> PyResult<Obj<'_>> {
    let app = py.import("chat_uploads")?;
    app.getattr("asyncio")?
        .call_method1("create_task", (app.call_method0("_sweep")?,))
}

#[pyfunction]
#[pyo3(signature=(user_id,ids,*,protected=None,through_cleaner=false))]
fn chat_available_uploads<'py>(
    user_id: &Obj<'py>,
    ids: &Obj<'py>,
    protected: Option<Obj<'py>>,
    through_cleaner: bool,
) -> PyResult<Obj<'py>> {
    // У прежних сообщений отметка из SQLite числовая.
    let protected =
        protected.unwrap_or_else(|| PyBool::new(user_id.py(), false).to_owned().into_any());
    chat_open_uploads(user_id, ids, &protected, through_cleaner)
}

#[pyfunction]
fn chat_chunk_request<'py>(
    request: &Obj<'py>,
    chat: &Obj<'py>,
    message: &Obj<'py>,
    step: &Obj<'py>,
    n: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    chat_source_chunk(&db(request.py())?, &uid(request)?, chat, message, step, n)
}

#[pyfunction]
fn chat_prior_summary<'py>(chat_id: &Obj<'py>, start: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = chat_id.py();
    dialog_prior_summary(
        &db(py)?,
        chat_id,
        start,
        py.import("chat_dialogs")?
            .getattr("SOURCE_FIELDS")?
            .cast()?,
        &py.import("ocr")?.getattr("RUNNING")?,
    )
}

#[pyfunction]
#[pyo3(signature=(user_id,chat_id,*,write=true))]
fn chat_current_row<'py>(
    user_id: &Obj<'py>,
    chat_id: &Obj<'py>,
    write: bool,
) -> PyResult<Obj<'py>> {
    chat_current(user_id, chat_id, write)
}

#[pyfunction]
fn chat_is_alive(row: &Obj<'_>) -> PyResult<bool> {
    let app = row.py().import("chat_core")?;
    chat_browser_alive(
        row,
        &app.getattr("clock")?.getattr("NOW")?,
        app.getattr("ALIVE_SEC")?.extract()?,
    )
}

#[pyfunction]
#[pyo3(signature=(text,atts,excerpts=None))]
fn chat_user_content<'py>(
    text: &str,
    atts: &List<'py>,
    excerpts: Option<&Dict<'py>>,
) -> PyResult<Obj<'py>> {
    crate::history::user_content(
        text,
        atts,
        excerpts,
        &atts.py().import("chat_core")?.getattr("_document")?,
    )
}

#[pyfunction]
fn chat_prefix_block<'py>(block: &str, content: &Obj<'py>) -> PyResult<Obj<'py>> {
    crate::context::edit_content(content.py(), content, block, true)
}

#[pyfunction]
#[pyo3(signature=(rows,model,*,oversized_text=None))]
fn chat_unsent_turns(
    rows: &List<'_>,
    model: Option<&str>,
    oversized_text: Option<&Bound<'_, PySet>>,
) -> PyResult<HashSet<String>> {
    let app = rows.py().import("chat_core")?;
    let mut unsent = app.getattr("UNSENT")?.extract::<Vec<String>>()?;
    unsent.push(
        app.getattr("upstream")?
            .getattr("DEPLOYMENT_DOWN")?
            .extract()?,
    );
    crate::history::refused_turns(
        rows,
        model,
        unsent,
        app.getattr("CONTEXT_WORDS")?.extract()?,
        oversized_text,
    )
}

#[pyfunction]
fn chat_photo_references<'py>(messages: &List<'py>, refs: &Dict<'py>) -> PyResult<List<'py>> {
    crate::context::photo_parts(messages.py(), messages, refs, None)
}

#[pyfunction]
fn chat_web_consent<'py>(
    chat_id: &Obj<'py>,
    row: &Obj<'py>,
    confirmed: bool,
    now: &Obj<'py>,
    kinds: &Obj<'py>,
    mcp_ids: &Obj<'py>,
) -> PyResult<()> {
    chat_check_web(chat_id, row, confirmed, now, kinds, mcp_ids)
}

#[pyfunction]
#[pyo3(signature=(user_id,conn,model,mcp_ids=None))]
fn chat_admit<'py>(
    user_id: &Obj<'py>,
    conn: &Obj<'py>,
    model: &Obj<'py>,
    mcp_ids: Option<Obj<'py>>,
) -> PyResult<()> {
    chat_admit_target(user_id, conn, model, &or_none(user_id.py(), mcp_ids))
}

#[pyfunction]
#[pyo3(signature=(chat_id,request_id,body=None))]
fn chat_receipt<'py>(
    chat_id: &Obj<'py>,
    request_id: &Obj<'py>,
    body: Option<Obj<'py>>,
) -> PyResult<Option<Obj<'py>>> {
    chat_turn_receipt(chat_id, request_id, &or_none(chat_id.py(), body))
}

#[pyfunction]
#[pyo3(signature=(conn,messages,limit,ratio,extra,*,mcp_model=false))]
fn chat_can_compact(
    conn: &Obj<'_>,
    messages: &Obj<'_>,
    limit: &Obj<'_>,
    ratio: f64,
    extra: i64,
    mcp_model: bool,
) -> PyResult<bool> {
    chat_can_summarize(conn, messages, limit, ratio, extra, mcp_model)
}

#[pyfunction]
#[pyo3(signature=(turns,limit,rate,*,mcp_tool=None,seed=""))]
fn chat_summary_plan<'py>(
    turns: &Obj<'py>,
    limit: i64,
    rate: f64,
    mcp_tool: Option<Obj<'py>>,
    seed: &str,
) -> PyResult<Option<(String, i64)>> {
    let py = turns.py();
    let seed = seed.into_pyobject(py)?;
    chat_plan_summary(turns, limit, rate, &or_none(py, mcp_tool), &seed)
}

#[pyfunction]
fn chat_prepare_cleaner<'py>(
    uid: &Obj<'py>,
    chat_id: &Obj<'py>,
    body: &Obj<'py>,
    atts: &List<'py>,
    model: &Obj<'py>,
    conn: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    chat_cleaner_messages(&db(uid.py())?, uid, chat_id, body, atts, model, conn)
}

#[pyfunction]
fn chat_estimate_request<'py>(
    request: &Obj<'py>,
    chat_id: &Obj<'py>,
    body: Value,
) -> PyResult<Task> {
    let user = uid(request)?;
    let row = request
        .py()
        .import("chat")?
        .call_method1("_chat_row", (&user, chat_id))?;
    Ok(chat_estimate(user.unbind(), row.unbind(), body))
}

#[pyfunction]
fn chat_direct_answer(
    py: Python<'_>,
    chat_id: Value,
    message_id: Value,
    body: Value,
    request: Value,
) -> PyResult<Task> {
    let auth = py.import("chat")?.getattr("auth")?;
    let guard = py
        .import("functools")?
        .call_method1("partial", (auth.getattr("recheck")?, &request))?;
    Ok(chat_put_answer(
        chat_id,
        message_id,
        body,
        request,
        guard.unbind(),
    ))
}

// Вызов отложен до фиксации вложений. Проверять доступ раньше нельзя:
// создание файлов может успеть пережить сессию браузера.
#[pyfunction]
fn internal_commit<'py>(
    guard: &Obj<'py>,
    args: &Bound<'py, PyTuple>,
    fields: &Dict<'py>,
) -> PyResult<Obj<'py>> {
    if !guard.is_none() {
        guard.call0()?;
    }
    guard
        .py()
        .import("chat_records")?
        .call_method("_finish", args, Some(fields))
}

#[pyfunction]
fn chat_complete_answer(
    py: Python<'_>,
    target: (Value, Value, Value),
    answer: (Value, Value),
    thought: Py<PyTuple>,
    guard: Value,
    fields: Py<PyDict>,
) -> PyResult<Task> {
    let required = (&target.2, &target.1, &answer.1, &answer.0).into_pyobject(py)?;
    let args = required.as_any().add(thought)?;
    let finish = py.import("functools")?.call_method1(
        "partial",
        (wrap_pyfunction!(internal_commit, py)?, guard, args, fields),
    )?;
    Ok(chat_finish_answer(target, answer, finish.unbind()))
}

#[pyfunction]
fn history_stop_jobs(user_id: i64) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            py.import("chat_project_files")?
                .call_method1("stop_uploads", (user_id,))?;
            let lifecycle = py.import("lifecycle")?;
            lifecycle.call_method1("run", (lifecycle.getattr("STOP_USER")?, user_id))
        })
        .await?;
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn history_barrier(user_id: i64, erase: bool, authorize: Value) -> Task {
    Task::new(move |io| async move {
        let epoch = Python::attach(|py| -> PyResult<Value> {
            let epoch = py
                .import("operations")?
                .call_method1("barrier", (user_id,))?;
            epoch.call_method0("__enter__")?;
            Ok(epoch.unbind())
        })?;
        let result = io
            .wait(|py| {
                let app = py.import("history")?;
                if erase {
                    app.call_method(
                        "_delete_all",
                        (user_id,),
                        Some(&obj!(py,"authorize"=>authorize)),
                    )
                } else {
                    app.call_method1("_stop_user", (user_id,))
                }
            })
            .await;
        Python::attach(|py| {
            match &result {
                Ok(_) => epoch.call_method1(py, "__exit__", (py.None(), py.None(), py.None()))?,
                Err(err) => epoch.call_method1(
                    py,
                    "__exit__",
                    (err.get_type(py), err.value(py), err.traceback(py)),
                )?,
            };
            result
        })
    })
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_tool_project, m)?)?;
    m.add_function(wrap_pyfunction!(chat_tool_entries, m)?)?;
    m.add_function(wrap_pyfunction!(chat_tool_selected, m)?)?;
    m.add_function(wrap_pyfunction!(chat_request_text, m)?)?;
    m.add_function(wrap_pyfunction!(chat_requested_formats, m)?)?;
    m.add_function(wrap_pyfunction!(chat_reply_docx, m)?)?;
    m.add_function(wrap_pyfunction!(chat_branch_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(chat_branch_start, m)?)?;
    m.add_function(wrap_pyfunction!(chat_branch_cleaner, m)?)?;
    m.add_function(wrap_pyfunction!(chat_branch_request, m)?)?;
    m.add_function(wrap_pyfunction!(chat_mapped_marks, m)?)?;
    m.add_function(wrap_pyfunction!(chat_mark_seen, m)?)?;
    m.add_function(wrap_pyfunction!(chat_session_open, m)?)?;
    m.add_function(wrap_pyfunction!(chat_repeat_scan, m)?)?;
    m.add_function(wrap_pyfunction!(chat_start_sweeper, m)?)?;
    m.add_function(wrap_pyfunction!(chat_available_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(chat_chunk_request, m)?)?;
    m.add_function(wrap_pyfunction!(chat_prior_summary, m)?)?;
    m.add_function(wrap_pyfunction!(chat_current_row, m)?)?;
    m.add_function(wrap_pyfunction!(chat_is_alive, m)?)?;
    m.add_function(wrap_pyfunction!(chat_user_content, m)?)?;
    m.add_function(wrap_pyfunction!(chat_prefix_block, m)?)?;
    m.add_function(wrap_pyfunction!(chat_unsent_turns, m)?)?;
    m.add_function(wrap_pyfunction!(chat_photo_references, m)?)?;
    m.add_function(wrap_pyfunction!(chat_web_consent, m)?)?;
    m.add_function(wrap_pyfunction!(chat_admit, m)?)?;
    m.add_function(wrap_pyfunction!(chat_receipt, m)?)?;
    m.add_function(wrap_pyfunction!(chat_can_compact, m)?)?;
    m.add_function(wrap_pyfunction!(chat_summary_plan, m)?)?;
    m.add_function(wrap_pyfunction!(chat_prepare_cleaner, m)?)?;
    m.add_function(wrap_pyfunction!(chat_estimate_request, m)?)?;
    m.add_function(wrap_pyfunction!(chat_direct_answer, m)?)?;
    m.add_function(wrap_pyfunction!(chat_complete_answer, m)?)?;
    m.add_function(wrap_pyfunction!(history_stop_jobs, m)?)?;
    m.add_function(wrap_pyfunction!(history_barrier, m)?)?;
    Ok(())
}
