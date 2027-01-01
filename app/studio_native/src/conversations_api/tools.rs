//! Каталог доступных инструментов, план и карточки остановленного хода.
use super::{Dict, List, db};
use crate::assistant_tools::{part_rejected, skill_parts};
use crate::dialog_messages::{dialog_expire_card, dialog_open_cards, dialog_recent_skill};
use crate::dialog_tool_actions::{dialog_skill_preview, dialog_todo_action};
use crate::dialog_toolbox::{dialog_table_sources, dialog_tables_offered, dialog_tool_specs};
use crate::pause_store::{pending_supersede, pending_unanswer};
use crate::sqlite::Obj;
use crate::tool_view::{question_card, todo_items};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn chat_tool_catalog<'py>(task: &Obj<'py>) -> PyResult<List<'py>> {
    let py = task.py();
    let app = py.import("chat_tools")?;
    let initial = (app.getattr("ASK_USER")?, app.getattr("TODO_WRITE")?).into_pyobject(py)?;
    let modules = (
        app.getattr("chat_native_tools")?,
        app.getattr("chat_tables")?,
        app.getattr("chat_documents")?,
    );
    let handlers = (
        app.getattr("chat_projects")?.getattr("scope")?,
        app.getattr("knowledge")?.getattr("offered")?,
        app.getattr("_knowledge_spec")?,
        app.getattr("parts_offered")?,
    );
    let specs = (
        app.getattr("MEMORY_SAVE")?,
        app.getattr("MEMORY_FORGET")?,
        app.getattr("RUN_PART")?,
    );
    dialog_tool_specs(
        task,
        &initial,
        modules,
        &app.getattr("memory")?,
        handlers,
        specs,
    )
}

#[pyfunction]
fn chat_parts_offered(chat_id: &Obj<'_>) -> PyResult<bool> {
    let row = dialog_recent_skill(&db(chat_id.py())?, chat_id)?;
    Ok(!row.is_none() && skill_parts(&row.get_item(0)?)?)
}

#[pyfunction]
fn chat_builtin_result<'py>(step: &Obj<'py>) -> PyResult<Obj<'py>> {
    crate::turn_material::builtin_text(step, &step.py().import("chat_tools")?.getattr("PART_CUT")?)
}

#[pyfunction]
fn chat_builtin_arguments<'py>(arguments: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = arguments.py();
    if arguments.call_method0("strip")?.is_truthy()? {
        py.import("web")?.call_method1("args_of", (arguments,))
    } else {
        Ok(PyDict::new(py).into_any())
    }
}

#[pyfunction]
fn chat_part_refusal<'py>(call: &Obj<'py>, words: &Obj<'py>) -> PyResult<Dict<'py>> {
    let args = chat_builtin_arguments(&call.getattr("arguments")?)?;
    let max = call
        .py()
        .import("chat_tools")?
        .getattr("PART_TITLE_MAX")?
        .extract()?;
    part_rejected(&args, words, max)
}

#[pyfunction]
fn chat_todo_items<'py>(arguments: &Obj<'py>) -> PyResult<Option<List<'py>>> {
    let app = arguments.py().import("chat_tools")?;
    todo_items(
        &chat_builtin_arguments(arguments)?,
        app.getattr("TODO_MAX")?.extract()?,
        app.getattr("TODO_TEXT_MAX")?.extract()?,
        app.getattr("TODO_STATUSES")?.cast()?,
    )
}

#[pyfunction]
fn chat_save_todo<'py>(task: &Obj<'py>, call: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = task.py();
    let app = py.import("chat_tools")?;
    let items = chat_todo_items(&call.getattr("arguments")?)?.into_pyobject(py)?;
    dialog_todo_action(
        &db(py)?,
        task,
        &items,
        &app.getattr("TODO_BAD")?,
        &app.getattr("TODO_SAVED")?,
    )
}

#[pyfunction]
fn chat_question_view<'py>(arguments: &Obj<'py>) -> PyResult<Option<Dict<'py>>> {
    let app = arguments.py().import("chat_tools")?;
    question_card(
        &chat_builtin_arguments(arguments)?,
        app.getattr("QUESTION_MAX")?.extract()?,
        app.getattr("OPTIONS_MAX")?.extract()?,
        app.getattr("OPTION_MAX")?.extract()?,
    )
}

#[pyfunction]
fn chat_offered_bases<'py>(task: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = task.py();
    let app = py.import("chat_tools")?;
    let bases = app
        .getattr("knowledge")?
        .call_method1("bases", (task.getattr("user_id")?,))?;
    let instructions = if bases.is_truthy()? {
        app.getattr("prompt_catalog")?
            .call_method1("render", ("kb_scenarios",))?
    } else {
        py.None().into_bound(py)
    };
    crate::turn::knowledge_spec(
        app.getattr("KNOWLEDGE_SEARCH")?.cast()?,
        &bases,
        &instructions,
    )
}

#[pyfunction]
fn chat_skill_preview<'py>(
    uid: &Obj<'py>,
    text: &Obj<'py>,
    skill_id: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let app = uid.py().import("chat_skills")?;
    dialog_skill_preview(
        uid,
        text,
        skill_id,
        &app.getattr("skills")?,
        &app.getattr("HTTPException")?,
    )
}

#[pyfunction]
fn chat_tables_available(task: &Obj<'_>) -> PyResult<bool> {
    let py = task.py();
    dialog_tables_offered(
        &db(py)?,
        task,
        &py.import("chat_tables")?.getattr("MAX_CHARS")?,
    )
}

#[pyfunction]
fn chat_table_sources<'py>(task: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = task.py();
    dialog_table_sources(
        &db(py)?,
        task,
        &py.import("chat_tables")?.getattr("MAX_CHARS")?,
    )
}

#[pyfunction]
fn chat_part_arguments(call: &Obj<'_>) -> PyResult<Option<(String, String)>> {
    let py = call.py();
    let app = py.import("chat_tools")?;
    let raw = call.getattr("arguments")?;
    let input = if raw.is_truthy()? {
        raw
    } else {
        "{}".into_pyobject(py)?.into_any()
    };
    let args = py.import("web")?.call_method1("args_of", (input,))?;
    Ok(crate::requests::part_arguments(
        &args,
        app.getattr("PART_TITLE_MAX")?.extract()?,
        app.getattr("PART_TASK_MAX")?.extract()?,
    ))
}

#[pyfunction]
fn chat_extend_parts(task: &Obj<'_>) -> PyResult<()> {
    let app = task.py().import("chat")?;
    crate::tool_execution::turn_parts_extend(
        task,
        app.getattr("PARTS_TOTAL_SEC")?.extract()?,
        app.getattr("STREAM_TOTAL_SEC")?.extract()?,
    )
}

#[pyfunction]
fn chat_part_request<'py>(task: &Obj<'py>, title: &str, job: &str) -> PyResult<List<'py>> {
    let py = task.py();
    let app = py.import("chat")?;
    crate::requests::part_request(
        task.getattr("messages")?.cast()?,
        task.getattr("steps")?.cast()?,
        title,
        job,
        py.import("chat_parts")?.getattr("NOTE")?.extract()?,
        app.getattr("HISTORY_RESULT_CHARS")?.extract()?,
        app.getattr("HISTORY_CUT")?.extract()?,
    )
}

#[pyfunction]
fn chat_arguments_view<'py>(arguments: &Obj<'py>) -> PyResult<List<'py>> {
    let py = arguments.py();
    let app = py.import("chat_pending")?;
    let args = app.getattr("web")?.call_method1("args_of", (arguments,))?;
    let args = if args.is_truthy()? {
        args.cast_into::<PyDict>()?
    } else {
        PyDict::new(py)
    };
    crate::pending::pending_arguments(
        &args,
        app.getattr("ARGS_MAX")?.extract()?,
        app.getattr("ARG_CHARS")?.extract()?,
    )
}

#[pyfunction]
fn chat_pending_target<'py>(task: &Obj<'py>, name: &Obj<'py>) -> PyResult<Option<List<'py>>> {
    crate::tool_policy::pending_tool_key(&task.getattr("mcp")?, name)
}

#[pyfunction]
fn chat_unanswer(message_id: &Obj<'_>) -> PyResult<()> {
    pending_unanswer(&db(message_id.py())?, message_id)
}

#[pyfunction]
fn chat_expire_card(row: &Obj<'_>) -> PyResult<()> {
    let py = row.py();
    let app = py.import("chat_pending")?;
    dialog_expire_card(
        &db(py)?,
        row,
        &app.getattr("clock")?.call_method0("NOW")?,
        app.getattr("RESOLVE")?.extract()?,
        &app.getattr("_unanswer")?,
    )
}

#[pyfunction]
fn chat_open_cards<'py>(chat_id: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = chat_id.py();
    let app = py.import("chat_pending")?;
    dialog_open_cards(
        &db(py)?,
        chat_id,
        &app.getattr("clock")?.getattr("NOW")?,
        app.getattr("PENDING_TTL_SEC")?.extract()?,
        &app.getattr("_expire")?,
        &app.getattr("_payload")?,
        app.getattr("VIEW")?.extract()?,
    )
}

#[pyfunction]
fn chat_supersede(chat_id: &Obj<'_>) -> PyResult<()> {
    let py = chat_id.py();
    let app = py.import("chat_pending")?;
    pending_supersede(
        &db(py)?,
        chat_id,
        app.getattr("RESOLVE")?.extract()?,
        &app.getattr("clock")?.getattr("NOW")?,
    )
}

#[pyfunction]
fn chat_start_reminders(py: Python<'_>) -> PyResult<Obj<'_>> {
    let app = py.import("chat_pending")?;
    app.setattr("STARTED", app.getattr("clock")?.call_method0("NOW")?)?;
    app.getattr("asyncio")?
        .call_method1("create_task", (app.call_method0("_reminders")?,))
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_tool_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(chat_parts_offered, m)?)?;
    m.add_function(wrap_pyfunction!(chat_builtin_result, m)?)?;
    m.add_function(wrap_pyfunction!(chat_builtin_arguments, m)?)?;
    m.add_function(wrap_pyfunction!(chat_part_refusal, m)?)?;
    m.add_function(wrap_pyfunction!(chat_todo_items, m)?)?;
    m.add_function(wrap_pyfunction!(chat_save_todo, m)?)?;
    m.add_function(wrap_pyfunction!(chat_question_view, m)?)?;
    m.add_function(wrap_pyfunction!(chat_offered_bases, m)?)?;
    m.add_function(wrap_pyfunction!(chat_skill_preview, m)?)?;
    m.add_function(wrap_pyfunction!(chat_tables_available, m)?)?;
    m.add_function(wrap_pyfunction!(chat_table_sources, m)?)?;
    m.add_function(wrap_pyfunction!(chat_part_arguments, m)?)?;
    m.add_function(wrap_pyfunction!(chat_extend_parts, m)?)?;
    m.add_function(wrap_pyfunction!(chat_part_request, m)?)?;
    m.add_function(wrap_pyfunction!(chat_arguments_view, m)?)?;
    m.add_function(wrap_pyfunction!(chat_pending_target, m)?)?;
    m.add_function(wrap_pyfunction!(chat_unanswer, m)?)?;
    m.add_function(wrap_pyfunction!(chat_expire_card, m)?)?;
    m.add_function(wrap_pyfunction!(chat_open_cards, m)?)?;
    m.add_function(wrap_pyfunction!(chat_supersede, m)?)?;
    m.add_function(wrap_pyfunction!(chat_start_reminders, m)?)?;
    Ok(())
}
