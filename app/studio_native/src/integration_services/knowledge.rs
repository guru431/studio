//! Запросы к провайдеру векторов и управление очередью индексирования.
//! Очередь освобождается до ожидания остановки, новый обработчик сохраняется.
use super::{Task, Value};
use crate::knowledge_index::knowledge_has_queue;
use crate::knowledge_provider::{
    knowledge_provider_reply, knowledge_rerank_reply, knowledge_rerank_request,
};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

#[pyfunction]
fn knowledge_post(connection: Value, path: String, data: Value, timeout: Value) -> Task {
    Task::new(move |io| async move {
        let reply = io
            .wait(|py| {
                let url = py
                    .import("connections")?
                    .call_method1("_api", (&connection,))?
                    .add(path)?;
                let options = obj!(py, "json"=>data, "timeout"=>timeout);
                py.import("upstream")?.call_method(
                    "request",
                    (connection, "POST", url),
                    Some(&options),
                )
            })
            .await;
        Python::attach(|py| {
            let gateway = py.import("upstream")?;
            let failure = py.import("knowledge")?.getattr("SourceError")?;
            let response = match reply {
                Err(e) if e.matches(py, &gateway.getattr("UpstreamRefused")?)? => {
                    return Err(PyErr::from_value(
                        failure.call1((e.value(py).getattr("reason")?,))?,
                    ));
                }
                Err(e) if e.matches(py, &py.import("httpx")?.getattr("HTTPError")?)? => {
                    return Err(PyErr::from_value(failure.call1((e.get_type(py).name()?,))?));
                }
                other => other?,
            };
            knowledge_provider_reply(response.bind(py), &gateway.getattr("json_body")?, &failure)
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn knowledge_rerank_query(source: Value, query: Value, documents: Value) -> Task {
    Task::new(move |io| async move {
        let reply = io
            .wait(|py| {
                let app = py.import("knowledge")?;
                let (connection, payload) = knowledge_rerank_request(
                    source.bind(py),
                    query.bind(py),
                    documents.bind(py),
                    &app.getattr("SourceError")?,
                )?;
                let timeout = app.getattr("TURN_TIMEOUT_SEC")?;
                app.call_method1("_post", (connection, "/rerank", payload, timeout))
            })
            .await?;
        Python::attach(|py| {
            let failure = py.import("knowledge")?.getattr("SourceError")?;
            knowledge_rerank_reply(reply.bind(py), documents.bind(py).len()?, &failure)?
                .into_py_any(py)
        })
    })
}

fn active(tasks: &Bound<'_, PyList>) -> PyResult<bool> {
    Ok(!tasks.is_empty() && !tasks.get_item(0)?.call_method0("done")?.is_truthy()?)
}

#[pyfunction]
fn knowledge_start_worker(workers: &Bound<'_, PyList>, drain: &Bound<'_, PyAny>) -> PyResult<()> {
    if !active(workers)? {
        let task = workers
            .py()
            .import("asyncio")?
            .call_method1("create_task", (drain.call0()?,))?;
        workers.del_slice(0, workers.len())?;
        workers.append(task)?;
    }
    Ok(())
}

#[pyfunction]
fn knowledge_stop_worker(workers: Py<PyList>) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let workers = workers.bind(py);
            let tasks = PyTuple::new(py, workers.iter())?;
            workers.del_slice(0, workers.len())?;
            for task in &tasks {
                task.call_method0("cancel")?;
            }
            py.import("asyncio")?.call_method(
                "gather",
                tasks,
                Some(&obj!(py, "return_exceptions"=>true)),
            )
        })
        .await?;
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn knowledge_stop_owner(uid: Value) -> Task {
    Task::new(move |io| async move {
        if Python::attach(|py| py.import("knowledge")?.getattr("ACTIVE_USER")?.eq(uid))? {
            io.wait(|py| py.import("knowledge")?.call_method0("stop"))
                .await?;
            Python::attach(|py| py.import("knowledge")?.call_method0("resume").map(drop))?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn knowledge_resume_worker(py: Python<'_>) -> PyResult<()> {
    if knowledge_has_queue(&py.import("state")?.getattr("DB")?)?.is_truthy()? {
        py.import("knowledge")?.call_method0("kick")?;
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(knowledge_post, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_rerank_query, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_start_worker, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_stop_worker, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_stop_owner, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_resume_worker, m)?)
}
