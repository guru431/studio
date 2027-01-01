//! Встроенные инструменты и расчёты по доступным таблицам диалога.
use crate::chat_sheet::{review_records, review_table};
use crate::dialog_library::{chat_table_query, chat_table_result};
use crate::sqlite::Obj;
use crate::table_sources::{table_documents, visible_tables};
use crate::turn_material::builtin_specs;
use pyo3::exceptions::PyAttributeError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

fn attr<'py>(item: &Obj<'py>, key: &str) -> PyResult<Obj<'py>> {
    match item.getattr(key) {
        Err(err) if err.is_instance_of::<PyAttributeError>(item.py()) => {
            Ok(item.py().None().into_bound(item.py()))
        }
        other => other,
    }
}

#[pyfunction]
pub(super) fn dialog_tool_restricted(task: &Obj<'_>) -> PyResult<bool> {
    let conn = attr(task, "conn")?;
    Ok(attr(task, "protected")?.is_truthy()?
        || !attr(task, "part")?.is_none()
        || attr(&conn, "cleaner")?.is_truthy()?
        || attr(&conn, "routed")?.is_truthy()?)
}
fn table_rows<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    max: &Obj<'py>,
    check: bool,
) -> PyResult<Obj<'py>> {
    let query = chat_table_query(task, max, check)?;
    db.call_method1("execute", query.cast::<PyTuple>()?)
}
#[pyfunction]
pub(super) fn dialog_table_sources<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    maximum: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    if dialog_tool_restricted(task)? {
        return Ok(PyDict::new(db.py()));
    }
    let messages = attr(task, "messages")?;
    if messages.is_none() {
        return Ok(PyDict::new(db.py()));
    }
    let visible = table_documents(&messages)?;
    if visible.is_empty() {
        return Ok(PyDict::new(db.py()));
    }
    visible_tables(&visible, &table_rows(db, task, maximum, false)?)
}
#[pyfunction]
pub(super) fn dialog_tables_offered<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    maximum: &Obj<'py>,
) -> PyResult<bool> {
    if dialog_tool_restricted(task)? {
        return Ok(false);
    }
    if attr(task, "estimating")?.is_truthy()? {
        return Ok(task.getattr("pending_table")?.is_truthy()?
            || !table_rows(db, task, maximum, true)?
                .call_method0("fetchone")?
                .is_none());
    }
    Ok(!dialog_table_sources(db, task, maximum)?.is_empty())
}
#[pyfunction]
pub(super) fn dialog_table_call<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    args: &Dict<'py>,
    maximum: &Obj<'py>,
    limit: usize,
) -> PyResult<Option<Dict<'py>>> {
    let Some(name) = args
        .get_item("filename")?
        .filter(|v| v.is_instance_of::<PyString>())
    else {
        return Ok(None);
    };
    let sources = dialog_table_sources(db, task, maximum)?;
    let Some(text) = sources.get_item(&name)? else {
        return Ok(None);
    };
    chat_table_result(text.extract()?, name.extract()?, args, limit).map(Some)
}
#[pyfunction]
pub(super) fn dialog_table_audit<'py>(
    inputs: (&str, &str),
    columns: (&str, &str, &str),
    criteria: &Dict<'py>,
    model: &Obj<'py>,
    parser: &Obj<'py>,
    limit: usize,
) -> PyResult<Option<Dict<'py>>> {
    let rows = review_records(inputs.0, "Исходные строки", parser, limit)?;
    let updates = review_records(inputs.1, "Поправки", parser, limit)?;
    review_table(
        &rows, &updates, columns.0, columns.1, columns.2, criteria, model, parser,
    )
}
#[pyfunction]
pub(super) fn dialog_tool_specs<'py>(
    task: &Obj<'py>,
    initial: &Bound<'py, PyTuple>,
    modules: Triple<'py>,
    memory: &Obj<'py>,
    handlers: Four<'py>,
    specs: Triple<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let (native, tables, documents) = modules;
    let (scope_of, offered, knowledge_spec, parts) = handlers;
    let (save_tool, forget_tool, run) = specs;
    let uid = task.getattr("user_id")?;
    let chat = task.getattr("chat_id")?;
    let scope = scope_of.call1((&uid, &chat))?;
    let enabled = native.call_method1("commands", (task,))?;
    let table = tables.call_method1("offered", (task,))?.is_truthy()?;
    let document = !attr(task, "protected")?.is_truthy()?
        && documents
            .call_method1("requested_formats", (task,))?
            .is_truthy()?;
    let save = memory
        .call_method1("enabled", (&uid, &scope))?
        .is_truthy()?;
    let forget = save
        && memory
            .call_method1("entry_ids", (&uid, &scope))?
            .is_truthy()?;
    let extra = (
        if table {
            Some(tables.getattr("SPEC")?)
        } else {
            None
        },
        if document {
            Some(documents.getattr("SPEC")?)
        } else {
            None
        },
        save.then_some(save_tool),
        forget.then_some(forget_tool),
        if offered.call1((&uid, &chat))?.is_truthy()? {
            Some(knowledge_spec.call1((task,))?)
        } else {
            None
        },
        parts.call1((chat,))?.is_truthy()?.then_some(run),
    )
        .into_pyobject(task.py())?;
    builtin_specs(initial, &native.getattr("SPECS")?, &enabled, &extra)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_tool_restricted, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_table_sources, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_tables_offered, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_table_call, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_table_audit, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_tool_specs, m)?)?;
    Ok(())
}
