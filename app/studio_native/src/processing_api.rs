//! Запросы к серверу обработки. Преобразование ошибок выполняется в том же
//! задании, что и приём тела, включая отказ при чтении очередного блока.
use crate::async_task::{Io, Task, Value};
use crate::processing_services::prefix;
use pyo3::prelude::*;
use pyo3::types::PyList;
use std::future::Future;

mod forms;
mod gallery;
mod pages;
mod recordings;
mod voices;
mod workbench;

pub(super) fn request<F>(
    run: impl FnOnce(Io) -> F,
    on_error: impl FnOnce(Python<'_>, PyErr) -> PyResult<Value> + Send + Sync + 'static,
) -> Task
where
    F: Future<Output = PyResult<Value>> + Send + Sync + 'static,
{
    Task::new(move |io| {
        let operation = run(io);
        async move {
            match operation.await {
                Err(error) => Python::attach(|py| on_error(py, error)),
                ok => ok,
            }
        }
    })
}

#[pyfunction]
fn board_history_entries(
    uid: i64,
    hidden: Value,
    limit: usize,
    offset: usize,
    ident: Value,
    queues: Value,
) -> Task {
    Task::new(move |io| async move {
        let (sections, media) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("jobs")?;
            let sections = crate::board_store::board_queues(
                &app.getattr("state")?.getattr("DB")?,
                uid,
                hidden.bind(py),
                ident.bind(py),
                app.getattr("HISTORY_TABLES")?.cast()?,
                queues.bind(py),
                (offset.saturating_add(limit)).try_into()?,
            )?;
            Ok((sections.unbind(), !hidden.bind(py).contains("media")?))
        })?;
        let entries = if media {
            io.wait(|py| {
                let app = py.import("jobs")?;
                app.getattr("asyncio")?.call_method1(
                    "to_thread",
                    (app.getattr("_workbench_items")?, uid, 0, ident, queues),
                )
            })
            .await?
        } else {
            Python::attach(|py| PyList::empty(py).into_any().unbind())
        };
        Python::attach(|py| {
            crate::jobs::job_history(sections.bind(py), entries.bind(py).cast()?, offset, limit)
                .map(|page| page.into_any().unbind())
        })
    })
}

#[pyfunction]
fn media_trash_request(uid: i64, id: &crate::sqlite::Obj<'_>, section: &str) -> PyResult<()> {
    let (module, message) = match section {
        "ocr" => ("ocr", "ocr %s: в корзине"),
        "translate" => ("translate", "перевод %s: в корзине"),
        "speech" => ("speeches", "озвучка %s: в корзине"),
        "transcribe" => ("transcripts", "расшифровка %s: в корзине"),
        _ => return Err(pyo3::exceptions::PyValueError::new_err("section")),
    };
    let app = id.py().import(module)?;
    let db = app.getattr("state")?.getattr("DB")?;
    if section == "translate" {
        crate::translation_service::translation_trash_record(&db, uid, id)?;
    } else {
        crate::audio_lifecycle::media_trash_item(&db, uid, id, module)?;
    }
    app.getattr("log")?
        .call_method1("info", (message, prefix(id)?))?;
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_trash_request, m)?)?;
    m.add_function(wrap_pyfunction!(board_history_entries, m)?)?;
    pages::register(m)?;
    recordings::register(m)?;
    voices::register(m)?;
    workbench::register(m)?;
    gallery::register(m)?;
    forms::register(m)
}
