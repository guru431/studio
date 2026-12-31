//! Чтение результата расшифровки, замена правок и отмена озвучки.
use super::prefix;
use crate::{
    async_task::{Task, Value},
    audio_lifecycle::audio_cancel_item,
    audio_queue::audio_active_jobs,
    gallery_requests::recording_export,
    recording_operations::{recording_edit, recording_remove_source},
    transcript_actions::{transcript_copy_path, transcript_edit_request, transcript_reset},
};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn recording_update(uid: i64, tid: Value, body: Option<Value>) -> Task {
    Task::new(move |io| async move {
        let (row, changes) = Python::attach(|py| {
            if let Some(body) = &body {
                transcript_edit_request(
                    &py.import("state")?.getattr("DB")?,
                    uid,
                    tid.bind(py),
                    body.bind(py),
                )
                .map(|(row, changed)| (row.unbind(), changed))
            } else {
                let row = py
                    .import("transcripts")?
                    .call_method1("_row", (uid, &tid))?;
                let ready = py
                    .import("transcripts")?
                    .call_method1("_ready", (&row,))?
                    .is_truthy()?;
                Ok((row.unbind(), ready))
            }
        })?;
        let Some(body) = body else {
            let result = if changes {
                Some(
                    io.wait(|py| {
                        py.import("transcripts")?
                            .call_method1("result_of", (uid, row))
                    })
                    .await?,
                )
            } else {
                None
            };
            return Python::attach(|py| {
                transcript_reset(
                    &py.import("state")?.getattr("DB")?,
                    uid,
                    tid.bind(py),
                    result.as_ref().map(|r| r.bind(py)),
                )
                .map(Bound::unbind)
            });
        };
        if !changes {
            return io
                .wait(|py| py.import("transcripts")?.call_method1("_full", (uid, row)))
                .await;
        }
        let result = io
            .wait(|py| {
                py.import("transcripts")?
                    .call_method1("result_of", (uid, row))
            })
            .await?;
        // После чтения файла берём последние правки и записываем их без ожидания.
        Python::attach(|py| {
            let app = py.import("transcripts")?;
            let segments = recording_edit(
                &py.import("state")?.getattr("DB")?,
                uid,
                tid.bind(py),
                body.bind(py),
                result.bind(py).get_item("segments")?.cast()?,
            )?;
            app.getattr("log")?
                .call_method1("info", ("расшифровка %s: правка", prefix(tid.bind(py))?))?;
            app.call_method1("_out", (app.call_method1("_row", (uid, tid))?, segments))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn recording_delete_source(uid: Value, tid: Value) -> Task {
    Task::new(move |io| async move {
        let (playback, path) = Python::attach(|py| {
            transcript_copy_path(
                &py.import("state")?.getattr("DB")?,
                uid.bind(py),
                tid.bind(py),
            )
            .map(|((id, row), path)| ((id.unbind(), row.unbind()), path.unbind()))
        })?;
        let info = io
            .wait(|py| {
                let inspect = py
                    .import("transcripts")?
                    .getattr("core")?
                    .getattr("transcript_copy_info")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (inspect, path))
            })
            .await?;
        let source = Python::attach(|py| {
            let app = py.import("transcripts")?;
            let actions = (
                app.getattr("operations")?.getattr("check")?,
                app.getattr("_done")?,
                app.getattr("media")?,
            );
            recording_remove_source(
                &py.import("state")?.getattr("DB")?,
                uid.bind(py),
                tid.bind(py),
                (playback.0.into_bound(py), playback.1.into_bound(py)),
                info.bind(py),
                actions,
                &app.getattr("HTTPException")?,
            )
            .map(|source| source.map(Bound::unbind))
        })?;
        if let Some(source) = source {
            io.wait(|py| {
                py.import("media")?
                    .call_method1("delete_async", (uid, source))
            })
            .await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn recording_export_file(uid: i64, tid: Value, format: String, lang: Value) -> Task {
    Task::new(move |io| async move {
        let row = Python::attach(|py| {
            py.import("transcripts")?
                .call_method1("_done", (uid, tid))
                .map(Bound::unbind)
        })?;
        let result = io
            .wait(|py| {
                py.import("transcripts")?
                    .call_method1("result_of", (uid, &row))
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("transcripts")?;
            let segments = app.call_method1("view", (&row, &result))?;
            recording_export(
                row.bind(py),
                result.bind(py),
                &segments,
                &format,
                lang.bind(py),
                &app.getattr("exports")?,
                &app.getattr("media")?.getattr("disposition")?,
            )?
            .into_py_any(py)
        })
    })
}

#[pyfunction]
fn audio_cancel_request(uid: i64, id: Value, transcript: bool) -> Task {
    Task::new(move |io| async move {
        let section = if transcript {
            "transcripts"
        } else {
            "speeches"
        };
        let jobs = Python::attach(|py| {
            audio_cancel_item(uid, id.bind(py), transcript)
                .map(|jobs| jobs.filter(|jobs| !jobs.is_empty()).map(Bound::unbind))
        })?;
        if let Some(jobs) = jobs {
            io.wait(|py| py.import(section)?.call_method1("_cancel", (jobs,)))
                .await?;
        }
        Python::attach(|py| {
            let row = py.import(section)?.call_method1("_row", (uid, id))?;
            Ok(obj!(py, "state"=>row.get_item("state")?)
                .into_any()
                .unbind())
        })
    })
}

#[pyfunction]
fn speech_cancel_chat(uid: i64, cid: Value) -> Task {
    Task::new(move |io| async move {
        let (jobs, dropped) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("speeches")?;
            let rows = app.call_method1("_chat_rows", (uid, &cid))?;
            let dropped =
                app.call_method("_drop_waiting", (uid,), Some(&obj!(py, "chat_id"=>&cid)))?;
            let jobs = audio_active_jobs(
                app.getattr("JOBS")?.cast()?,
                &py.None().into_bound(py),
                &rows,
            )?;
            Ok((jobs.unbind(), dropped.unbind()))
        })?;
        io.wait(|py| py.import("speeches")?.call_method1("_cancel", (&jobs,)))
            .await?;
        Python::attach(|py| {
            let app = py.import("speeches")?;
            app.getattr("log")?.call_method1(
                "info",
                (
                    "чат озвучки %s: отменён, снято из очереди %d, остановлено %d",
                    prefix(cid.bind(py))?,
                    dropped,
                    jobs.bind(py).len(),
                ),
            )?;
            let rows = app.call_method1("_chat_rows", (uid, cid))?;
            let after = app.call_method1("_chat_out", (rows,))?;
            Ok(obj!(py, "state"=>after.get_item("state")?)
                .into_any()
                .unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(recording_update, m)?)?;
    m.add_function(wrap_pyfunction!(recording_delete_source, m)?)?;
    m.add_function(wrap_pyfunction!(recording_export_file, m)?)?;
    m.add_function(wrap_pyfunction!(audio_cancel_request, m)?)?;
    m.add_function(wrap_pyfunction!(speech_cancel_chat, m)?)
}
