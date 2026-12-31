//! Аренда слота OCR вне раздела, завершение освобождения и повторные запросы страниц.
use super::{listeners::timeout, prefix};
use crate::{
    async_task::{Task, Value},
    processing_flows::document_delivery::wait_release,
    scan_intake::scan_retry_request,
    scan_lifecycle::scan_leased,
    scan_requests::{ScanBorrow, scan_release_tasks},
    scan_sources::scan_launch_layer,
    sqlite::Obj,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyTimeoutError;
use pyo3::prelude::*;

#[pyfunction]
fn scan_borrow_slot(key: String, uid: i64, conn: Value) -> Task {
    Task::new(move |io| async move {
        let mut lease = ScanBorrow::new(key, uid);
        Python::attach(|py| lease.__enter__(py))?;
        let result = async {
            io.wait(|py| {
                py.import("ocr")?
                    .getattr("speech")?
                    .call_method1("free_card", (&conn,))
            })
            .await?;
            Python::attach(|py| lease.acquired(conn.bind(py)))?;
            // Потребитель использует карту до выхода из контекста. Отмена приходит сюда же.
            io.emit(Python::attach(|py| py.None())).await
        }
        .await;
        Python::attach(|py| match &result {
            Ok(()) => lease.finish(&py.None().into_bound(py)),
            Err(e) => lease.finish(e.value(py).as_any()),
        })?;
        if lease.releasing {
            let released = io
                .wait(|py| py.import("ocr")?.call_method0("_settle"))
                .await;
            Python::attach(|py| lease.released(py))?;
            released?;
        }
        result.map(|()| Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn scan_settle_owner(uid: i64) -> Task {
    Task::new(move |io| async move {
        let plan = Python::attach(|py| {
            scan_release_tasks(py, uid)
                .map(|p| p.map(|(tasks, budget)| (tasks.into_any().unbind(), budget)))
        })?;
        let Some((tasks, budget)) = plan else {
            return Python::attach(|py| true.into_py_any(py));
        };
        let result = timeout(&io, budget, |_| wait_release(io.clone(), uid, tasks)).await;
        Python::attach(|py| {
            if let Err(e) = result {
                if !e.is_instance_of::<PyTimeoutError>(py) {
                    return Err(e);
                }
            }
            (!scan_leased(py.import("ocr")?.getattr("LEASED")?.cast()?, uid)?).into_py_any(py)
        })
    })
}

#[pyfunction]
fn scan_queue_layer(uid: i64, id: &Obj<'_>) -> PyResult<bool> {
    let py = id.py();
    let app = py.import("ocr")?;
    let row = app.call_method1("_readable", (uid, id))?;
    let operations = app.getattr("operations")?;
    let lookup = (
        app.getattr("_lines_conn")?,
        app.getattr("_private_scan")?,
        app.getattr("cleaner_route")?.getattr("refuse_ocr")?,
    );
    let checks = (
        operations.getattr("check")?,
        app.getattr("_check_queue")?,
        operations.getattr("capture")?,
    );
    let state = (
        app.getattr("LINES_FAILED")?.cast_into()?,
        app.getattr("JOBS")?.cast_into()?,
        app.getattr("Job")?,
    );
    let queued = scan_launch_layer(
        &py.import("state")?.getattr("DB")?,
        uid,
        id,
        &row,
        app.getattr("QUEUED")?.extract()?,
        lookup,
        checks,
        state,
        &app.getattr("clock")?.getattr("NOW")?,
    )?;
    if queued {
        app.getattr("log")?.call_method1(
            "info",
            ("распознавание %s: ищу строки для PDF", prefix(id)?),
        )?;
    }
    Ok(queued)
}

#[pyfunction]
fn scan_request_retry<'py>(uid: i64, id: &Obj<'py>, body: &Obj<'py>) -> PyResult<Obj<'py>> {
    let app = id.py().import("ocr")?;
    let actions = (
        app.getattr("_source")?,
        app.getattr("again")?,
        app.getattr("retry")?,
    );
    let (id, changed) = scan_retry_request(
        uid,
        id,
        &app.call_method1("_row", (uid, id))?,
        body,
        actions,
        &app.getattr("HTTPException")?,
    )?;
    app.call_method1("kick", (uid,))?;
    if changed {
        app.getattr("log")?
            .call_method1("info", ("ocr %s: заново другим движком", prefix(&id)?))?;
    }
    app.call_method1("_out", (app.call_method1("_row", (uid, id))?,))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan_borrow_slot, m)?)?;
    m.add_function(wrap_pyfunction!(scan_settle_owner, m)?)?;
    m.add_function(wrap_pyfunction!(scan_queue_layer, m)?)?;
    m.add_function(wrap_pyfunction!(scan_request_retry, m)?)
}
