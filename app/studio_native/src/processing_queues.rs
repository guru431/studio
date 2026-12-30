//! Очереди распознавания, перевода, расшифровок и озвучки.
use super::{end_binding, prefix};
use crate::{
    async_task::{Io, Task, Value},
    audio_lifecycle::audio_dispatch_next,
    document_execution::DocumentExecution,
    document_jobs::scan_leases,
    document_queues::{document_cancel_request, translation_claim},
    scan_intake::scan_finish_lease,
    scan_lifecycle::{ScanRelease, scan_release_answer},
    scan_requests::{DocumentRunner, document_stop_running, start_queue},
    scan_run::process_pages,
    scan_updates::{scan_cancel_state, scan_job_record},
    service_records::service_put_setting,
    translation_process::process_translation,
};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

#[pyfunction]
fn audio_run_queue(uid: Value, recording: bool) -> Task {
    Task::new(move |io| async move {
        Python::attach(start_queue)?;
        loop {
            let item = Python::attach(|py| {
                audio_dispatch_next(&py.import("state")?.getattr("DB")?, uid.bind(py), recording)
                    .map(|job| job.map(Bound::unbind))
            })?;
            let Some(task) = item else { break };
            // Задание создано под собственной эпохой. Снятие раннера не отменяет его.
            io.wait(|py| {
                let aio = py.import("asyncio")?;
                aio.call_method(
                    "gather",
                    (aio.call_method1("shield", (task,))?,),
                    Some(&obj!(py,"return_exceptions"=>true)),
                )
            })
            .await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn document_run_queue(uid: i64, lane: Option<String>) -> Task {
    Task::new(move |io| async move {
        Python::attach(start_queue)?;
        let scan = lane.is_none();
        let runner = DocumentRunner::new(uid, lane);
        let work = async {
            while let Some(job) =
                Python::attach(|py| runner.__next__(py).map(|job| job.map(Bound::unbind)))?
            {
                if !scan {
                    io.wait(|py| py.import("translate")?.call_method1("run", (job,)))
                        .await?;
                    continue;
                }
                let binding = Python::attach(|py| -> PyResult<_> {
                    let operations = py.import("operations")?;
                    let mut epoch = job.bind(py).getattr("epoch")?;
                    if !epoch.is_truthy()? {
                        epoch = operations.call_method1("snapshot", (uid,))?;
                    }
                    let binding = operations.call_method1("restore", (epoch,))?;
                    binding.call_method0("__enter__")?;
                    Ok(binding.unbind())
                })?;
                let result = io
                    .wait(|py| py.import("ocr")?.call_method1("run", (job,)))
                    .await;
                end_binding(&binding)?;
                result?;
            }
            Ok(Python::attach(|py| py.None()))
        }
        .await;
        Python::attach(|py| runner.finish(py))?;
        work
    })
}

async fn process(
    io: Io,
    job: &Value,
    row: Value,
    scan: bool,
    execution: &mut DocumentExecution,
) -> PyResult<()> {
    let source = Python::attach(|py| job.clone_ref(py));
    let lines = if scan {
        let lines = Python::attach(|py| {
            let db = py.import("state")?.getattr("DB")?;
            execution.start_scan(
                &db,
                row.bind(py),
                py.import("clock")?.call_method0("NOW")?.extract()?,
            )
        })?;
        let copy = Python::attach(|py| row.clone_ref(py));
        execution.result = Some(process_pages(io, source, copy, lines).await?);
        lines
    } else {
        Python::attach(|py| -> PyResult<()> {
            let job = job.bind(py);
            let preferences = py
                .import("translate")?
                .call_method1("preferences", (job.getattr("user_id")?,))?;
            job.setattr("glossary", preferences.get_item(0)?)?;
            job.setattr("tone", preferences.get_item(1)?)?;
            Ok(())
        })?;
        execution.result =
            Some(process_translation(io, source, Python::attach(|py| row.clone_ref(py))).await?);
        false
    };
    Python::attach(|py| {
        let log = py
            .import(if scan { "ocr" } else { "translate" })?
            .getattr("log")?;
        let code = prefix(&job.bind(py).getattr("id")?)?;
        if scan && !lines {
            log.call_method1(
                "info",
                (
                    "распознавание %s: готово, %d стр.",
                    code,
                    row.bind(py).get_item("pages")?,
                ),
            )?;
        } else {
            let message = if scan {
                "распознавание %s: строки для PDF найдены"
            } else {
                "перевод %s: готово"
            };
            log.call_method1("info", (message, code))?;
        }
        Ok(())
    })
}

#[pyfunction]
fn document_process_item(job: Value, scan: bool) -> Task {
    Task::new(move |io| async move {
        let row = Python::attach(|py| -> PyResult<_> {
            let db = py.import("state")?.getattr("DB")?;
            if scan {
                Ok(Some(
                    scan_job_record(&db, &job.bind(py).getattr("id")?)?.unbind(),
                ))
            } else {
                Ok(translation_claim(
                    &db,
                    job.bind(py),
                    &py.import("translate")?.getattr("JOBS")?,
                    &py.import("clock")?.getattr("NOW")?,
                )?
                .filter(|value| !value.is_none())
                .map(Bound::unbind))
            }
        })?;
        let Some(row) = row else {
            return Ok(Python::attach(|py| py.None()));
        };
        let mut execution = DocumentExecution::new(Python::attach(|py| job.clone_ref(py)), scan);
        let result = process(io.clone(), &job, row, scan, &mut execution).await;
        Python::attach(|py| -> PyResult<()> {
            match result {
                Ok(()) => {
                    execution.finish(py.None().bind(py))?;
                }
                Err(e) => {
                    if !execution.finish(e.value(py))? {
                        return Err(e);
                    }
                }
            }
            Ok(())
        })?;
        if scan {
            io.wait(|py| py.import("ocr")?.call_method0("_settle"))
                .await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn document_cancel_item(uid: Value, id: Value, translation: bool) -> Task {
    Task::new(move |io| async move {
        let (state, scan) = Python::attach(|py| -> PyResult<_> {
            let app = py.import(if translation { "translate" } else { "ocr" })?;
            let db = py.import("state")?.getattr("DB")?;
            let row = if translation {
                app.call_method1("_row", (&uid, &id))?
            } else {
                scan_cancel_state(&db, id.bind(py), uid.bind(py))?
            };
            let (state, queued, scan) = document_cancel_request(
                &db,
                id.bind(py),
                &row,
                &app.getattr("JOBS")?,
                &app.getattr("_finish")?,
                (
                    app.getattr("CANCELLED")?.extract()?,
                    app.getattr("CANCELLING")?.extract()?,
                ),
                translation,
                &app.getattr("HTTPException")?,
            )?;
            if queued && !translation {
                app.getattr("log")?.call_method1(
                    "info",
                    ("распознавание %s: отменено в очереди", prefix(id.bind(py))?),
                )?;
                app.call_method0("settle_later")?;
            }
            Ok((state, scan.map(Bound::unbind)))
        })?;
        if let Some(scan) = scan {
            io.wait(|py| {
                py.import("translate")?
                    .call_method1("_cancel_scan", (uid, scan))
            })
            .await?;
        }
        Python::attach(|py| state.into_py_any(py))
    })
}

#[pyfunction]
fn document_drain_queues(translation: bool, uid: Option<i64>) -> Task {
    Task::new(move |io| async move {
        let tasks = Python::attach(|py| -> PyResult<_> {
            let tasks = document_stop_running(py, translation, uid)?;
            Ok(PyTuple::new(py, tasks)?.unbind())
        })?;
        let pending = Python::attach(|py| !tasks.bind(py).is_empty());
        if pending || uid.is_none() {
            io.wait(|py| {
                py.import("asyncio")?.call_method(
                    "gather",
                    tasks.bind(py),
                    Some(&obj!(py,"return_exceptions"=>true)),
                )
            })
            .await?;
        }
        Python::attach(|py| {
            let app = py.import("ocr")?;
            if uid.is_some() {
                if !translation || pending {
                    app.call_method0("settle_later")?;
                }
            } else if !translation {
                let leased = app.getattr("LEASED")?;
                if leased.is_truthy()? {
                    service_put_setting(
                        &py.import("state")?.getattr("DB")?,
                        &app.getattr("LEASE_KEY")?,
                        &scan_leases(leased.cast()?)?,
                    )?;
                }
            }
            Ok(py.None())
        })
    })
}

async fn request_release(io: &Io, conn: &Value) -> PyResult<Value> {
    let reply = io
        .wait(|py| {
            let url = format!("{}/pages/ocr-release", conn.bind(py).getattr("base_url")?);
            py.import("upstream")?.call_method(
                "request",
                (conn, "POST", url),
                Some(&obj!(py,
            "timeout"=>py.import("ocr")?.getattr("RELEASE_TIMEOUT_SEC")?, "json"=>PyDict::new(py))),
            )
        })
        .await;
    Python::attach(|py| match reply {
        Err(e)
            if e.is_instance(py, &py.import("upstream")?.getattr("UpstreamRefused")?)
                || e.is_instance(py, &py.import("httpx")?.getattr("HTTPError")?) =>
        {
            Ok(e.into_value(py).into_any())
        }
        result => result,
    })
}

#[pyfunction]
fn scan_release_slot(conn: Value, busy: Value) -> Task {
    Task::new(move |io| async move {
        let mut policy = Python::attach(|py| {
            ScanRelease::new(
                conn.bind(py),
                py.import("ocr")?.getattr("RELEASE_RETRIES")?.extract()?,
            )
        })?;
        while Python::attach(|py| policy.pending(busy.bind(py)))? {
            let result = request_release(&io, &conn).await?;
            if !Python::attach(|py| {
                policy.retry(
                    result.bind(py),
                    &py.import("upstream")?.getattr("UpstreamRefused")?,
                    &py.import("ocr")?.getattr("log")?,
                )
            })? {
                break;
            }
            io.wait(|py| {
                py.import("clock")?
                    .call_method1("SLEEP", (py.import("ocr")?.getattr("RETRY_SEC")?,))
            })
            .await?;
        }
        Python::attach(|py| policy.settled.into_py_any(py))
    })
}

#[pyfunction]
fn scan_release_manual(conn: Value) -> Task {
    Task::new(move |io| async move {
        if Python::attach(|py| py.import("ocr")?.call_method0("_scanning")?.is_truthy())? {
            return Python::attach(|py| {
                Ok(obj!(py,"state"=>"busy","message"=>"идёт распознавание")
                    .into_any()
                    .unbind())
            });
        }
        let reply = request_release(&io, &conn).await?;
        Python::attach(|py| {
            let reply = reply.bind(py);
            let upstream = py.import("upstream")?;
            if reply.is_instance_of::<pyo3::exceptions::PyException>() {
                let message = format!("шлюз недоступен: {}", reply.get_type().name()?);
                return Ok(obj!(py,"state"=>"error","message"=>message)
                    .into_any()
                    .unbind());
            }
            scan_release_answer(
                reply,
                conn.bind(py),
                py.import("ocr")?.getattr("LEASED")?.cast()?,
                &upstream.getattr("message")?,
                &upstream.getattr("gateway_error")?,
            )
            .map(|response| response.into_any().unbind())
        })
    })
}

#[pyfunction]
fn scan_release_idle() -> Task {
    Task::new(move |io| async move {
        let leases: Vec<(Value, Value)> = Python::attach(|py| {
            py.import("ocr")?
                .getattr("LEASED")?
                .cast::<PyDict>()?
                .items()
                .extract()
        })?;
        for (url, conn) in leases {
            if Python::attach(|py| py.import("ocr")?.call_method0("_scanning")?.is_truthy())? {
                break;
            }
            let done = io
                .wait(|py| {
                    let app = py.import("ocr")?;
                    app.call_method1("release", (&conn, app.getattr("_scanning")?))
                })
                .await?;
            Python::attach(|py| {
                let app = py.import("ocr")?;
                if done.is_truthy(py)? {
                    scan_finish_lease(
                        &app.getattr("LEASED")?,
                        url.bind(py),
                        conn.bind(py),
                        &app.getattr("_scanning")?,
                    )?;
                }
                Ok::<_, PyErr>(())
            })?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(audio_run_queue, m)?)?;
    m.add_function(wrap_pyfunction!(document_run_queue, m)?)?;
    m.add_function(wrap_pyfunction!(document_process_item, m)?)?;
    m.add_function(wrap_pyfunction!(document_cancel_item, m)?)?;
    m.add_function(wrap_pyfunction!(document_drain_queues, m)?)?;
    m.add_function(wrap_pyfunction!(scan_release_slot, m)?)?;
    m.add_function(wrap_pyfunction!(scan_release_manual, m)?)?;
    m.add_function(wrap_pyfunction!(scan_release_idle, m)?)
}
