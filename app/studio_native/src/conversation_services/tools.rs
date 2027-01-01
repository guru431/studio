//! Допуск встроенных команд и обработка ошибок проверки таблиц.
use super::db;
use crate::assistant_tools::project_commands;
use crate::async_task::{Task, Value};
use crate::chat_sheet::unique_pairs;
use crate::chat_submission::rejected;
use crate::conversation_flows::chat_project_action;
use crate::dialog_toolbox::{dialog_table_audit, dialog_table_call, dialog_tool_restricted};
use crate::mcp::table_json;
use crate::sqlite::Obj;
use pyo3::exceptions::{
    PyAttributeError, PyKeyError, PyOSError, PyRecursionError, PyTypeError, PyValueError,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
use std::collections::HashSet;

type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
fn chat_tool_commands(task: &Obj<'_>) -> PyResult<HashSet<String>> {
    if dialog_tool_restricted(task)? {
        return Ok(HashSet::new());
    }
    let app = task.py().import("chat_native_tools")?;
    let request = app
        .getattr("chat_documents")?
        .call_method1("_request_text", (task,))?;
    project_commands(request.extract()?, &app.getattr("NAMES")?)
}

fn handled(py: Python<'_>, e: &PyErr) -> PyResult<bool> {
    if e.is_instance_of::<PyValueError>(py)
        || e.is_instance_of::<PyKeyError>(py)
        || e.is_instance_of::<PyTypeError>(py)
        || e.is_instance_of::<PyAttributeError>(py)
        || e.is_instance_of::<PyOSError>(py)
    {
        return Ok(true);
    }
    let app = py.import("chat_native_tools")?;
    Ok(e.is_instance(py, &app.getattr("HTTPException")?)
        || e.is_instance(py, &app.getattr("media")?.getattr("StorageError")?)
        || e.is_instance(py, &app.getattr("documents")?.getattr("DocumentError")?)
        || e.is_instance(py, &app.getattr("httpx")?.getattr("HTTPError")?)
        || e.is_instance(py, &app.getattr("upstream")?.getattr("UpstreamRefused")?))
}

#[pyfunction]
fn chat_tool_action(task: Value, action: String, args: Value) -> Task {
    Task::new(move |io| async move {
        let allowed = Python::attach(|py| {
            py.import("chat_native_tools")?
                .call_method1("commands", (&task,))?
                .contains(&action)
        })?;
        if !allowed {
            return Python::attach(|py| {
                Ok(
                    obj!(py,"kind"=>"document","error"=>"Укажите команду в начале сообщения.")
                        .into_any()
                        .unbind(),
                )
            });
        }
        let result = io
            .wait(|py| {
                let action = chat_project_action(
                    task,
                    action,
                    args.bind(py).cast::<PyDict>()?.clone().unbind(),
                );
                py.import("studio_native")?
                    .call_method1("execute", (action,))
            })
            .await;
        Python::attach(|py| match result {
            Err(e) if handled(py, &e)? => {
                let message = "Проверьте параметры, доступ к личному проекту и размер файлов.";
                Ok(obj!(py,"kind"=>"document","error"=>message)
                    .into_any()
                    .unbind())
            }
            other => other,
        })
    })
}

#[pyfunction]
fn chat_table_call<'py>(task: &Obj<'py>, args: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = task.py();
    let app = py.import("chat_tables")?;
    let csv = app.getattr("csv")?;
    let limit = csv.call_method0("field_size_limit")?.extract()?;
    match dialog_table_call(&db(py)?, task, args, &app.getattr("MAX_CHARS")?, limit) {
        Err(err)
            if err.is_instance_of::<PyValueError>(py)
                || err.is_instance(py, &csv.getattr("Error")?) =>
        {
            Ok(obj!(py,"kind"=>"table","error"=>err.value(py).str()?))
        }
        Err(err) => Err(err),
        Ok(None) => Ok(
            obj!(py,"kind"=>"table","error"=>"Для этого вызова нужна одна видимая исходная таблица с указанным именем."),
        ),
        Ok(Some(result)) => Ok(result),
    }
}

// Резервный разбор сохраняет номер строки и точное имя повторённого ключа.
#[pyfunction]
pub(crate) fn chat_table_json<'py>(
    py: Python<'py>,
    text: &str,
    field: &str,
    line: usize,
) -> PyResult<Obj<'py>> {
    match table_json(py, text) {
        Err(e)
            if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyRecursionError>(py) => {
        }
        other => return other,
    }
    let app = py.import("chat_tables")?;
    let unique = py.import("functools")?.call_method(
        "partial",
        (wrap_pyfunction!(unique_pairs, py)?,),
        Some(&obj!(py,"field"=>field,"line"=>line,"duplicate"=>app.getattr("DuplicateField")?)),
    )?;
    let options = obj!(py,"parse_float"=>py.get_type::<PyString>(),"object_pairs_hook"=>unique);
    app.getattr("json")?
        .call_method("loads", (text,), Some(&options))
}

#[pyfunction]
pub(crate) fn chat_table_review<'py>(
    inputs: (&str, &str),
    columns: (&str, &str, &str),
    criteria: &Dict<'py>,
    model: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = criteria.py();
    let app = py.import("chat_tables")?;
    let limit = app
        .getattr("csv")?
        .call_method0("field_size_limit")?
        .extract()?;
    match dialog_table_audit(
        inputs,
        columns,
        criteria,
        model,
        &app.getattr("_json")?,
        limit,
    )? {
        Some(result) => Ok(result),
        None => Err(PyErr::from_value(app.call_method1(
            "InputError",
            ("В ответе модели нужны группы и их числовые суммы.",),
        )?)),
    }
}

#[pyfunction]
fn chat_check_table<'py>(body: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = body.py();
    let app = py.import("chat_dialogs")?;
    let tables = app.getattr("chat_tables")?;
    let result = tables.call_method("audit", (), Some(body.call_method0("model_dump")?.cast()?));
    match result {
        Err(e) if e.is_instance(py, &tables.getattr("InputError")?) => {
            Err(rejected(&app, 422, "input", e.value(py).str()?)?)
        }
        Err(e)
            if e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyRecursionError>(py)
                || e.is_instance(py, &tables.getattr("csv")?.getattr("Error")?) =>
        {
            Err(rejected(
                &app,
                422,
                "input",
                "Проверьте имена столбцов, группы и условия отбора.",
            )?)
        }
        other => other,
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_tool_commands, m)?)?;
    m.add_function(wrap_pyfunction!(chat_tool_action, m)?)?;
    m.add_function(wrap_pyfunction!(chat_table_call, m)?)?;
    m.add_function(wrap_pyfunction!(chat_table_json, m)?)?;
    m.add_function(wrap_pyfunction!(chat_table_review, m)?)?;
    m.add_function(wrap_pyfunction!(chat_check_table, m)?)?;
    Ok(())
}
