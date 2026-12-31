//! Встроенные инструменты одного ответа. Результат фонового чтения можно
//! прикрепить только после повторной сверки доступа в транзакции публикации.
use crate::assistant_tools::knowledge_tool_result;
use crate::async_task::{Task, Value};
use crate::chat_actions::chat_builtin;
use crate::conversation::knowledge_arguments;
use crate::dialog_tool_actions::{
    dialog_memory_action, dialog_project_verify, project_tool_result, project_tool_start,
};
use crate::knowledge_ingest::knowledge_search_scope;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
pub(crate) fn chat_project_action(task: Value, action: String, args: Py<PyDict>) -> Task {
    Task::new(move |io| async move {
        let (op, project, plan) = Python::attach(|py| -> PyResult<_> {
            let (op, pid, plan) = project_tool_start(task.bind(py), &action, args.bind(py))?;
            Ok((op.map(Bound::unbind), pid.into_py_any(py)?, plan.unbind()))
        })?;
        let Some(op) = op else { return Ok(plan) };
        let output = io.wait(|py| Ok(op.into_bound(py))).await?;
        let (step, file) = Python::attach(|py| -> PyResult<_> {
            let (step, file) = project_tool_result(&action, plan.bind(py), output.bind(py))?;
            Ok((
                step.map(|step| step.into_any().unbind()),
                file.into_py_any(py)?,
            ))
        })?;
        if let Some(step) = step {
            return Ok(step);
        }
        let names = io.wait(|py| {
            let app = py.import("chat_native_tools")?;
            let checks = (app.getattr("project")?,app.getattr("library_search")?.getattr("recall")?,
                app.getattr("knowledge_records")?.getattr("document")?,app.getattr("selected")?);
            let verify = py.import("functools")?.call_method1("partial",(
                wrap_pyfunction!(dialog_project_verify,py)?,&task,project,action,plan,checks,
            ))?;
            let options = obj!(py,"limit"=>py.import("chat_documents")?.getattr("MAX_FILES")?,"finalize"=>verify);
            let args = (task.getattr(py,"user_id")?,task.getattr(py,"chat_id")?,task.getattr(py,"message_id")?,PyList::new(py,[file])?);
            py.import("chat_project_files")?.call_method("store_attachments",args,Some(&options))
        }).await?;
        Python::attach(|py| {
            let name = names.bind(py).get_item(0)?;
            Ok(obj!(py,"kind"=>"document","documents"=>1,"text"=>format!("Под ответом доступен файл {name}")).into_any().unbind())
        })
    })
}

#[pyfunction]
fn chat_memory_request(task: Value, call: Value) -> Task {
    Task::new(move |io| async move {
        let (step, view) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_tools")?;
            let checks = (
                py.import("chat_projects")?.getattr("scope")?,
                py.import("protected_policy")?.getattr("dialog")?,
                app.getattr("_args")?,
                app.getattr("HTTPException")?,
            );
            let labels = (
                app.getattr("MEMORY_OFF")?,
                app.getattr("MEMORY_PROTECTED")?,
                app.getattr("MEMORY_SAVED")?,
                app.getattr("MEMORY_GONE")?,
                app.getattr("MEMORY_FORGOTTEN")?,
            );
            let (step, view) = dialog_memory_action(
                task.bind(py),
                call.bind(py),
                py.import("memory")?.as_any(),
                checks,
                labels,
            )?;
            Ok((step.into_any().unbind(), view.map(Bound::unbind)))
        })?;
        if let Some(view) = view {
            io.wait(|py| {
                py.import("chat_pending")?
                    .call_method1("pause", (task, "confirm", call, view))
            })
            .await?;
        }
        Ok(step)
    })
}

fn bad_query(py: Python<'_>) -> PyResult<Value> {
    let words = py.import("chat_tools")?.getattr("KNOWLEDGE_ARGS")?;
    Ok(obj!(py,"kind"=>"knowledge","error"=>words)
        .into_any()
        .unbind())
}

#[pyfunction]
fn chat_knowledge_request(task: Value, call: Value) -> Task {
    Task::new(move |io| async move {
        let parsed = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_tools")?;
            let knowledge = py.import("knowledge")?;
            let args = app.call_method1("_args", (call.getattr(py, "arguments")?,))?;
            let Ok(args) = args.cast::<PyDict>() else {
                return Ok(None);
            };
            let limit = knowledge.getattr("QUERY_MAX")?.extract()?;
            let Some((query, ids, filtered)) = knowledge_arguments(args, limit)? else {
                return Ok(None);
            };
            let ids = ids.unwrap_or_else(|| py.None().into_bound(py));
            let (scope, internal) = knowledge_search_scope(
                task.bind(py),
                &ids,
                &knowledge,
                &py.import("protected_policy")?.getattr("dialog")?,
            )?;
            Ok(Some((
                args.clone().unbind(),
                query.unbind(),
                filtered,
                scope.unbind(),
                internal,
            )))
        })?;
        let Some((args, query, filtered, scope, internal)) = parsed else {
            return Python::attach(bad_query);
        };
        if filtered {
            let result = io
                .wait(|py| {
                    py.import("knowledge_records")?
                        .call_method1("filtered", (task, args, scope, internal))
                })
                .await;
            return Python::attach(|py| match result {
                Err(err)
                    if err.is_instance_of::<PyValueError>(py)
                        || err.is_instance_of::<PyTypeError>(py)
                        || err
                            .is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?) =>
                {
                    bad_query(py)
                }
                other => other,
            });
        }
        let hits = io
            .wait(|py| {
                let scope = scope.bind(py);
                scope.set_item("cache", task.getattr(py, "knowledge_cache")?)?;
                scope.set_item("internal", internal)?;
                py.import("knowledge")?.call_method(
                    "search",
                    (task.getattr(py, "user_id")?, &query),
                    Some(scope),
                )
            })
            .await?;
        Python::attach(|py| {
            let knowledge = py.import("knowledge")?;
            let refs = knowledge.call_method1("hits_view", (&hits,))?;
            let result = knowledge_tool_result(
                query.bind(py).extract()?,
                hits.bind(py).cast()?,
                &refs,
                knowledge.getattr("NOTHING")?.extract()?,
            )?;
            Ok(result.into_any().unbind())
        })
    })
}

#[pyfunction]
fn chat_run_builtin(task: Value, call: Value) -> Task {
    Task::new(move |io| async move {
        let (operation, step) = Python::attach(|py| -> PyResult<_> {
            let (operation, step) = chat_builtin(task.bind(py), call.bind(py))?;
            Ok((operation.map(Bound::unbind), step.map(Bound::unbind)))
        })?;
        if let Some(op) = operation {
            let result = io.wait(|py| Ok(op.into_bound(py))).await?;
            return Ok(step.unwrap_or(result));
        }
        Ok(step.unwrap_or_else(|| Python::attach(|py| py.None())))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_project_action, m)?)?;
    m.add_function(wrap_pyfunction!(chat_memory_request, m)?)?;
    m.add_function(wrap_pyfunction!(chat_knowledge_request, m)?)?;
    m.add_function(wrap_pyfunction!(chat_run_builtin, m)?)?;
    Ok(())
}
