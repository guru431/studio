//! Очереди расшифровок и озвучки. Отмена по запросу не прерывает
//! завершение задания при разрыве HTTP-соединения.
use super::prefix;
use crate::{
    async_task::{Io, Task, Value},
    audio_execution::{audio_cancel_tasks, transcript_repeat_job},
    audio_history::speech_interrupted,
    audio_lifecycle::{recording_read_source, recording_request, service, speech_read_part},
    audio_queue::audio_active_jobs,
    audio_updates::transcript_interrupted,
    narration_operations::speech_trash_chat,
    speech_sources::{speech_enqueue, transcript_card},
    sqlite::Obj,
    translation_intake::fail,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
fn audio_restart_queue(py: Python<'_>, recording: bool) -> PyResult<()> {
    let app = service(py, recording)?;
    let db = app.getattr("state")?.getattr("DB")?;
    let interrupted = app.getattr("INTERRUPTED")?;
    let now = app.getattr("clock")?.getattr("NOW")?;
    if recording {
        let count = transcript_interrupted(&db, &interrupted, &now.call0()?)?;
        if count.is_truthy()? {
            app.getattr("log")?
                .call_method1("warning", ("расшифровки: %d прервано перезапуском", count))?;
        }
        app.call_method0("import_mcp_history")?;
    } else {
        let count = speech_interrupted(
            &db,
            interrupted.extract()?,
            &now,
            app.getattr("KEPT_NOTE")?.extract()?,
        )?;
        if count > 0 {
            app.getattr("log")?
                .call_method1("warning", ("озвучки: %d прервано перезапуском", count))?;
        }
    }
    Ok(())
}

async fn cancel(io: &Io, jobs: Value, runners: Option<Py<PyList>>) -> PyResult<Value> {
    io.wait(|py| {
        let aio = py.import("asyncio")?;
        let wait = audio_cancel_tasks(jobs.bind(py), runners.as_ref().map(|list| list.bind(py)))?;
        let pending = if runners.is_none() {
            let shield = aio.getattr("shield")?;
            let held = wait
                .iter()
                .map(|task| shield.call1((task,)))
                .collect::<PyResult<Vec<_>>>()?;
            PyTuple::new(py, held)?
        } else {
            PyTuple::new(py, wait.iter())?
        };
        aio.call_method(
            "gather",
            pending,
            Some(&obj!(py, "return_exceptions"=>true)),
        )
    })
    .await
}

#[pyfunction]
fn audio_cancel_jobs(jobs: Value) -> Task {
    Task::new(move |io| async move {
        cancel(&io, jobs, None).await?;
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn audio_stop_queue(recording: bool, uid: Value) -> Task {
    Task::new(move |io| async move {
        let (jobs, runners) = Python::attach(|py| -> PyResult<_> {
            let app = service(py, recording)?;
            let runners = if uid.is_none(py) {
                let active = app.getattr("RUNNERS")?.cast_into::<PyDict>()?.values();
                Some(active.unbind())
            } else {
                app.call_method1("_drop_waiting", (&uid,))?;
                None
            };
            let jobs = audio_active_jobs(
                app.getattr("JOBS")?.cast()?,
                uid.bind(py),
                py.None().bind(py),
            )?;
            Ok((jobs.into_any().unbind(), runners))
        })?;
        cancel(&io, jobs, runners).await?;
        Python::attach(|py| {
            if uid.is_none(py) {
                // Ждущие остаются в БД. Эпоху им назначит resume.
                service(py, recording)?
                    .getattr("EPOCHS")?
                    .call_method0("clear")?;
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn recording_upload_request(uid: i64, request: Value) -> Task {
    Task::new(move |io| async move {
        let (upload, kind) = Python::attach(|py| -> PyResult<_> {
            let request = request.bind(py);
            let ((name, mime, length, kind), (conn, model, mcp), language) =
                recording_request(uid, request)?;
            let start = service(py, true)?.call_method(
                "enqueue_stream",
                (
                    request,
                    request.call_method0("stream")?,
                    name,
                    mime,
                    conn,
                    model,
                    language,
                ),
                Some(&obj!(py, "length"=>length, "mcp_source"=>mcp)),
            )?;
            Ok((start.unbind(), kind.unbind()))
        })?;
        let result = io.wait(|py| Ok(upload.into_bound(py))).await?;
        Python::attach(|py| {
            if kind.is_truthy(py)? {
                service(py, true)?
                    .getattr("MINUTES")?
                    .set_item(result.bind(py).get_item("id")?, kind)?;
            }
            Ok(result)
        })
    })
}

#[pyfunction]
fn recording_start_queued<'py>(uid: &Obj<'py>, tid: &Obj<'py>) -> PyResult<Obj<'py>> {
    let app = service(uid.py(), true)?;
    let epoch = app.getattr("operations")?.call_method1("capture", (uid,))?;
    app.getattr("EPOCHS")?.set_item(tid, epoch)?;
    app.call_method1("kick", (uid,))?;
    app.getattr("log")?
        .call_method1("info", ("расшифровка %s: принята", prefix(tid)?))?;
    app.call_method1("_out", (app.call_method1("_row", (uid, tid))?,))
}

#[pyfunction]
fn recording_choose_language<'py>(value: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = value.py();
    let app = service(py, true)?;
    match app.getattr("speech")?.call_method1("language_of", (value,)) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            Err(PyErr::from_value(app.call_method1(
                "_bad",
                ("язык распознавания — Авто, русский или английский",),
            )?))
        }
        result => result,
    }
}

#[pyfunction]
fn recording_repeat_request<'py>(
    uid: &Obj<'py>,
    tid: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let app = service(uid.py(), true)?;
    let row = app.call_method1("_row", (uid, tid))?;
    transcript_repeat_job(
        &app.getattr("state")?.getattr("DB")?,
        uid,
        tid,
        &row,
        body,
        (
            app.getattr("TERMINAL")?,
            app.getattr("QUEUED")?,
            app.getattr("media")?,
        ),
        (
            app.getattr("mcp_sections")?,
            app.getattr("_source")?,
            app.getattr("operations")?.getattr("check")?,
        ),
        (app.getattr("_mcp_language")?, app.getattr("_language")?),
        (
            app.getattr("_full_queue")?,
            app.getattr("_busy")?,
            app.getattr("media")?.getattr("alive")?,
        ),
        (
            app.getattr("clock")?.getattr("NOW")?,
            app.getattr("_start_queued")?,
            app.getattr("_enqueue")?,
        ),
        &app.getattr("HTTPException")?,
    )
}

#[pyfunction]
fn recording_request_limits(uid: i64, connection_id: Value, model: Value) -> Task {
    Task::new(move |io| async move {
        let limits = io
            .wait(|py| {
                let app = service(py, true)?;
                let (conn, model): (Obj, Obj) = app
                    .getattr("sections")?
                    .call_method1("resolve", (uid, "transcribe", connection_id, model))?
                    .extract()?;
                app.getattr("speech")?.call_method1("limits", (conn, model))
            })
            .await?;
        Python::attach(|py| {
            let app = service(py, true)?;
            Ok(obj!(py, "max_seconds"=>limits.getattr(py, "max_seconds")?, "total_max"=>app.getattr("TOTAL_MAX")?, "total_slack"=>app.getattr("TOTAL_SLACK")?).into_any().unbind())
        })
    })
}

#[pyfunction]
fn recording_result_of(uid: Value, row: Value) -> Task {
    Task::new(move |io| async move {
        let (legacy, source) = Python::attach(|py| {
            recording_read_source(
                &py.import("state")?.getattr("DB")?,
                uid.bind(py),
                row.bind(py),
            )
            .map(|(legacy, value)| (legacy, value.unbind()))
        })?;
        if legacy {
            return Ok(source);
        }
        io.wait(|py| {
            let app = service(py, true)?;
            app.getattr("asyncio")?.call_method1(
                "to_thread",
                (
                    app.getattr("core")?.getattr("recording_read_result")?,
                    source,
                ),
            )
        })
        .await
    })
}

#[pyfunction]
#[pyo3(signature=(row, segments=None))]
fn recording_card<'py>(row: &Obj<'py>, segments: Option<Obj<'py>>) -> PyResult<Obj<'py>> {
    let py = row.py();
    let app = service(py, true)?;
    let card = transcript_card(
        &app.getattr("state")?.getattr("DB")?,
        row,
        &segments.unwrap_or_else(|| py.None().into_bound(py)),
        app.getattr("JOBS")?.cast()?,
        app.getattr("speech")?.getattr("LABEL")?.extract()?,
        (
            app.getattr("edits_of")?,
            app.getattr("detail")?,
            app.getattr("waiting")?,
        ),
        &app.getattr("mcp_sections")?
            .getattr("public_media_source")?,
    )?;
    app.getattr("card")?
        .call_method1("mark", (card, "transcribe", row))
}

#[pyfunction]
fn recording_full(uid: i64, row: Value) -> Task {
    Task::new(move |io| async move {
        let ready = Python::attach(|py| -> PyResult<_> {
            Ok(row.bind(py).get_item("legacy")?.is_truthy()?
                || service(py, true)?
                    .call_method1("_ready", (&row,))?
                    .is_truthy()?)
        })?;
        if !ready {
            return Python::attach(|py| {
                service(py, true)?
                    .call_method1("_out", (row,))
                    .map(Bound::unbind)
            });
        }
        let result = io
            .wait(|py| service(py, true)?.call_method1("result_of", (uid, &row)))
            .await?;
        Python::attach(|py| {
            let app = service(py, true)?;
            let segments = app.call_method1("view", (&row, result))?;
            app.call_method1("_out", (row, segments)).map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn speech_drop_unused(uid: i64, media_id: Value) -> Task {
    Task::new(move |io| async move {
        let remove = Python::attach(|py| -> PyResult<_> {
            Ok(media_id.is_truthy(py)?
                && !py
                    .import("media")?
                    .call_method1("referenced", (uid, &media_id))?
                    .is_truthy()?)
        })?;
        if remove {
            io.wait(|py| {
                py.import("media")?
                    .call_method1("delete_async", (uid, media_id))
            })
            .await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn speech_check_dialog(uid: i64, origin_id: &Obj<'_>) -> PyResult<()> {
    let py = origin_id.py();
    let app = service(py, false)?;
    let protected = app.getattr("protected_policy")?.call_method(
        "dialog",
        (uid, origin_id),
        Some(&obj!(py, "message_id"=>true)),
    )?;
    if protected.is_truthy()? {
        return fail(
            &app.getattr("HTTPException")?,
            409,
            "protected",
            app.getattr("PROTECTED_READ")?.extract()?,
        );
    }
    Ok(())
}

#[pyfunction]
pub(super) fn new_id(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("uuid")?.call_method0("uuid4")?.getattr("hex")
}

#[pyfunction]
fn speech_enqueue_request<'py>(
    uid: &Obj<'py>,
    engine: Triple<'py>,
    sample: Triple<'py>,
    text: &str,
    chat: &Obj<'py>,
    limit: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let app = service(py, false)?;
    let limit = if limit.is_truthy()? {
        limit.extract()?
    } else {
        app.call_method1("part_max", (&engine.0,))?.extract()?
    };
    let (first, count) = speech_enqueue(
        &app.getattr("state")?.getattr("DB")?,
        uid,
        engine,
        sample,
        text,
        limit,
        chat,
        (
            app.getattr("QUEUED")?,
            app.getattr("clock")?.call_method0("NOW")?.extract()?,
            app.getattr("PART_STEP")?.extract()?,
        ),
        (
            wrap_pyfunction!(new_id, py)?.into_any(),
            app.getattr("EPOCHS")?,
            app.getattr("operations")?.getattr("capture")?,
        ),
        &app.getattr("HTTPException")?,
    )?;
    app.call_method1("kick", (uid,))?;
    app.getattr("log")?.call_method1(
        "info",
        ("озвучка %s: принята, частей %d", prefix(&first)?, count),
    )?;
    Ok(first)
}

#[pyfunction]
fn speech_trash_request(uid: &Obj<'_>, cid: &Obj<'_>) -> PyResult<()> {
    let app = service(cid.py(), false)?;
    let rows = app.call_method1("_chat_rows", (uid, cid))?;
    // Нет await между выбором очереди и отметкой удаления.
    speech_trash_chat(
        &app.getattr("state")?.getattr("DB")?,
        uid,
        cid,
        &rows,
        &app.getattr("TERMINAL")?,
        (
            app.getattr("_drop_waiting")?,
            app.getattr("clock")?.getattr("NOW")?,
        ),
        &app.getattr("HTTPException")?,
    )?;
    app.getattr("log")?.call_method1(
        "info",
        (
            "чат озвучки %s: в корзине, записей %d",
            prefix(cid)?,
            rows.len()?,
        ),
    )?;
    Ok(())
}

#[pyfunction]
fn speech_request_part(uid: i64, sid: Value, index: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = service(py, false)?;
            app.call_method1("_row", (uid, &sid))?;
            let part = speech_read_part(
                &app.getattr("JOBS")?.call_method1("get", (sid,))?,
                index.bind(py),
                &app.getattr("HTTPException")?,
            )?;
            let range = request
                .bind(py)
                .getattr("headers")?
                .call_method1("get", ("range",))?;
            app.getattr("asyncio")?.call_method1(
                "to_thread",
                (
                    app.getattr("core")?.getattr("speech_output_part")?,
                    part,
                    range,
                ),
            )
        })
        .await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(audio_restart_queue, m)?)?;
    m.add_function(wrap_pyfunction!(audio_cancel_jobs, m)?)?;
    m.add_function(wrap_pyfunction!(audio_stop_queue, m)?)?;
    m.add_function(wrap_pyfunction!(recording_upload_request, m)?)?;
    m.add_function(wrap_pyfunction!(recording_start_queued, m)?)?;
    m.add_function(wrap_pyfunction!(recording_choose_language, m)?)?;
    m.add_function(wrap_pyfunction!(recording_repeat_request, m)?)?;
    m.add_function(wrap_pyfunction!(recording_request_limits, m)?)?;
    m.add_function(wrap_pyfunction!(recording_result_of, m)?)?;
    m.add_function(wrap_pyfunction!(recording_card, m)?)?;
    m.add_function(wrap_pyfunction!(recording_full, m)?)?;
    m.add_function(wrap_pyfunction!(speech_drop_unused, m)?)?;
    m.add_function(wrap_pyfunction!(speech_check_dialog, m)?)?;
    m.add_function(wrap_pyfunction!(speech_enqueue_request, m)?)?;
    m.add_function(wrap_pyfunction!(speech_trash_request, m)?)?;
    m.add_function(wrap_pyfunction!(speech_request_part, m)?)
}
