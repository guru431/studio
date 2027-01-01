//! Общая очередь озвучки и расшифровок, допуск записи и публикация звука.
use crate::{
    agent_json::json_decode,
    audio_dispatch::{audio_failure, audio_running, speech_current_part},
    audio_execution::{audio_finish_unstarted, audio_take_next, transcript_after_upload},
    audio_queue::audio_wait,
    audio_updates::{
        speech_move_to_trash, transcript_duration, transcript_legacy_result,
        transcript_move_to_trash,
    },
    recording_operations::{recording_upload_fields, recording_upload_plan},
    scan_updates::scan_move_to_trash,
    speech_history::{speech_part, transcript_headers},
    sqlite::Obj,
};
use pyo3::exceptions::{PyFileNotFoundError, PyOSError, PyTimeoutError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type D<'py> = Bound<'py, PyDict>;
type Outcome<'py> = (&'static str, Obj<'py>, D<'py>);
type Upload<'py> = (String, String, Option<u64>, Obj<'py>);
type Source<'py> = (Upload<'py>, Triple<'py>, Obj<'py>);
type Part<'py> = (Bound<'py, PyBytes>, u16, Option<&'static str>, D<'py>);

pub(super) fn service(py: Python<'_>, recording: bool) -> PyResult<Obj<'_>> {
    Ok(py
        .import(if recording { "transcripts" } else { "speeches" })?
        .into_any())
}

fn failure<'py>(
    app: &Obj<'py>,
    status: u16,
    code: &str,
    message: impl IntoPyObject<'py>,
) -> PyResult<PyErr> {
    Ok(PyErr::from_value(app.call_method1(
        "HTTPException",
        (status, obj!(app.py(),"code"=>code,"message"=>message)),
    )?))
}

#[pyclass]
struct FinishUnstarted {
    recording: bool,
    job: Py<PyAny>,
}

#[pymethods]
impl FinishUnstarted {
    fn __call__(&self, task: &Obj<'_>) -> PyResult<()> {
        let py = task.py();
        let app = service(py, self.recording)?;
        audio_finish_unstarted(
            app.getattr("JOBS")?.cast()?,
            self.job.bind(py),
            app.getattr("INTERRUPTED")?.extract()?,
            &app.getattr("_finish")?,
        )
    }
}

#[pyfunction]
pub(super) fn audio_dispatch_next<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    recording: bool,
) -> PyResult<Option<Obj<'py>>> {
    let py = db.py();
    let app = service(py, recording)?;
    let operations = app.getattr("operations")?;
    let fields = if recording {
        (
            app.getattr("clock")?.getattr("NOW")?,
            app.getattr("MINUTES")?,
            app.getattr("DUBBING")?,
        )
    } else {
        let none = py.None().into_bound(py);
        (none.clone(), none.clone(), none)
    };
    let claimed = audio_take_next(
        db,
        app.getattr("DISPATCH")?.extract()?,
        uid,
        (app.getattr("EPOCHS")?, app.getattr("JOBS")?),
        (
            app.getattr("connections")?.getattr("get")?,
            app.getattr("HTTPException")?,
            app.getattr("Job")?,
        ),
        fields,
        &operations.getattr("snapshot")?,
    )?;
    let Some((epoch, job)) = claimed else {
        return Ok(None);
    };
    // asyncio копирует контекст при создании задачи. Следующее задание получит собственную эпоху.
    let binding = operations.call_method1("restore", (epoch,))?;
    binding.call_method0("__enter__")?;
    let created = (|| -> PyResult<Obj<'py>> {
        let task = app
            .getattr("asyncio")?
            .call_method1("create_task", (app.call_method1("run", (&job,))?,))?;
        job.setattr("task", &task)?;
        Ok(task)
    })();
    binding.call_method1("__exit__", (py.None(), py.None(), py.None()))?;
    let task = created?;
    // Отмена до первого шага корутины не выполняет её finally.
    let finish = FinishUnstarted {
        recording,
        job: job.unbind(),
    };
    task.call_method1("add_done_callback", (Py::new(py, finish)?,))?;
    Ok(Some(task))
}

#[pyfunction]
pub(super) fn audio_retry_card(
    job: &Obj<'_>,
    recording: bool,
    since: Option<f64>,
    label: Option<&str>,
) -> PyResult<f64> {
    let app = service(job.py(), recording)?;
    let timeout = app.getattr("WAIT_MAX_SEC")?;
    let now = app.getattr("clock")?.call_method0("NOW")?.extract()?;
    let Some(start) = audio_wait(job, since, now, timeout.extract()?, label)? else {
        let minutes = timeout.call_method1("__floordiv__", (60,))?;
        return Err(PyErr::from_value(app.call_method1(
            "JobError",
            (format!(
                "карта занята дольше {minutes} минут — попробуйте позже"
            ),),
        )?));
    };
    app.call_method1("_store", (job,))?;
    Ok(start)
}

#[pyfunction]
pub(super) fn audio_job_error<'py>(
    job: &Obj<'py>,
    err: &Obj<'py>,
    recording: bool,
) -> PyResult<Outcome<'py>> {
    let app = service(job.py(), recording)?;
    let expected = err.is_instance(&app.getattr("JobError")?)?
        || err.is_instance(&app.getattr("audio")?.getattr("AudioError")?)?
        || err.is_instance(&app.getattr("speech")?.getattr("SpeechError")?)?
        || err.is_instance(&app.getattr("media")?.getattr("StorageError")?)?;
    let title = if recording {
        "расшифровка"
    } else {
        "озвучка"
    };
    let id = job
        .getattr("id")?
        .extract::<String>()?
        .chars()
        .take(8)
        .collect::<String>();
    let (kind, level, format, reason) = if expected {
        (
            "expected",
            "info",
            "ошибка %s",
            err.get_type().getattr("__name__")?,
        )
    } else if err.is_instance(&app.getattr("HTTPException")?)? {
        ("http", "info", "отказ %s", err.getattr("status_code")?)
    } else {
        (
            "internal",
            "warning",
            "сбой %s",
            err.get_type().getattr("__name__")?,
        )
    };
    let outcome = audio_failure(err, kind)?;
    app.getattr("log")?
        .call_method1(level, (format!("{title} %s: {format}"), id, reason))?;
    Ok(outcome)
}

#[pyfunction]
pub(super) fn audio_cancel_item<'py>(
    uid: i64,
    id: &Obj<'py>,
    recording: bool,
) -> PyResult<Option<Bound<'py, PyList>>> {
    let py = id.py();
    let app = service(py, recording)?;
    app.call_method1("_row", (uid, id))?;
    let job = app.getattr("JOBS")?.call_method1("get", (id,))?;
    if audio_running(&job)? {
        return Ok(Some(PyList::new(py, [job])?));
    }
    if app.call_method1("_drop_waiting", (uid, id))?.is_truthy()? {
        let prefix = id.extract::<String>()?.chars().take(8).collect::<String>();
        let title = if recording {
            "расшифровка"
        } else {
            "озвучка"
        };
        app.getattr("log")?
            .call_method1("info", (format!("{title} %s: снята из очереди"), prefix))?;
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn media_trash_item(db: &Obj<'_>, uid: i64, id: &Obj<'_>, module: &str) -> PyResult<()> {
    let app = match module {
        "transcripts" | "speeches" | "ocr" => db.py().import(module)?,
        _ => return Err(PyValueError::new_err("media section")),
    };
    let row = app.call_method1("_row", (uid, id))?;
    if !app.getattr("TERMINAL")?.contains(row.get_item("state")?)? {
        return Err(failure(&app, 409, "running", "сначала отмените")?);
    }
    let now = app.getattr("clock")?.call_method0("NOW")?;
    match module {
        "transcripts" => transcript_move_to_trash(db, &now, id),
        "speeches" => speech_move_to_trash(db, &now, id),
        _ => scan_move_to_trash(db, &now, id),
    }
}

#[pyfunction]
pub(super) fn recording_request<'py>(uid: i64, request: &Obj<'py>) -> PyResult<Source<'py>> {
    let app = service(request.py(), true)?;
    let selection = app
        .getattr("mcp_sections")?
        .call_method1("media_source_header", (request,))?;
    let headers = request.getattr("headers")?;
    let (raw, connection, chosen) = transcript_headers(&headers)?;
    let method = if selection.is_truthy()? {
        "_mcp_language"
    } else {
        "_language"
    };
    let language = app.call_method1(method, (raw,))?;
    let engine = app
        .call_method1("_source", (uid, &selection, connection, chosen))?
        .extract()?;
    if app.call_method1("_full_queue", (uid,))?.is_truthy()? {
        return Err(PyErr::from_value(app.call_method0("_busy")?));
    }
    let fields = recording_upload_fields(
        &headers,
        app.getattr("NAME_MAX")?.extract()?,
        &app.getattr("forms")?,
        &app.getattr("minutes")?.getattr("FORMS")?,
        &selection,
        &app.getattr("HTTPException")?,
    )?;
    Ok((fields, engine, language))
}

fn restricted<'py>(app: &Obj<'py>) -> PyResult<Obj<'py>> {
    app.getattr("lock_policy")?
        .getattr("RESTRICTED")?
        .call_method0("get")
}

#[pyfunction]
pub(super) fn recording_reserve<'py>(
    uid: i64,
    request: &Obj<'py>,
    engine: Triple<'py>,
    length: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let app = service(request.py(), true)?;
    let plan = recording_upload_plan(
        uid,
        &restricted(&app)?,
        &request.getattr("headers")?,
        engine,
        (app.getattr("_full_queue")?, app.getattr("_busy")?),
        &app.getattr("_bad")?,
        &app.getattr("HTTPException")?,
    )?;
    if !length.is_none() && length.gt(app.getattr("UPLOAD_MAX")?)? {
        return Err(failure(&app, 413, "too_big", "запись больше 1 ГиБ")?);
    }
    Ok(plan)
}

#[pyfunction]
pub(super) fn recording_recheck(
    uid: &Obj<'_>,
    request: &Obj<'_>,
    source: &Obj<'_>,
    dub: &Obj<'_>,
) -> PyResult<()> {
    let app = service(request.py(), true)?;
    app.getattr("auth")?.call_method1("recheck", (request,))?;
    transcript_after_upload(
        uid,
        source,
        &restricted(&app)?,
        dub.is_truthy()?,
        (
            app.getattr("_full_queue")?,
            app.getattr("media")?.getattr("alive")?,
            app.getattr("operations")?.getattr("check")?,
        ),
        &app.getattr("_busy")?,
        &app.getattr("HTTPException")?,
    )
}

#[pyfunction]
pub(super) fn recording_measured(db: &Obj<'_>, job: &Obj<'_>, seconds: &Obj<'_>) -> PyResult<bool> {
    let py = db.py();
    transcript_duration(db, seconds, &job.getattr("id")?)?;
    let dubbing = job.getattr("dubbing")?.is_truthy()?;
    if dubbing && seconds.gt(py.import("video_dub")?.getattr("MAX_SECONDS")?)? {
        return Err(PyErr::from_value(service(py, true)?.call_method1(
            "JobError",
            ("Для озвучки по репликам выберите до 600 секунд",),
        )?));
    }
    Ok(dubbing)
}

#[pyfunction]
pub(super) fn recording_length(job: &Obj<'_>, seconds: &Obj<'_>) -> PyResult<()> {
    let py = job.py();
    let app = service(py, true)?;
    if job.getattr("dubbing")?.is_truthy()? {
        let engine = py
            .import("video_dub")?
            .call_method1("connection", (job, "transcribe"))?;
        job.setattr("conn", engine.get_item(0)?)?;
        job.setattr("model", engine.get_item(1)?)?;
    }
    let maximum = app.getattr("TOTAL_MAX")?;
    if seconds.gt(maximum.add(app.getattr("TOTAL_SLACK")?)?)? {
        let hours = maximum.call_method1("__floordiv__", (3600,))?;
        return Err(PyErr::from_value(app.call_method1(
            "JobError",
            (format!("запись длиннее {hours} ч — разделите её"),),
        )?));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn recording_read_source<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    row: &Obj<'py>,
) -> PyResult<(bool, Obj<'py>)> {
    let app = service(db.py(), true)?;
    let media = app.getattr("media")?;
    if row.get_item("legacy")?.is_truthy()? {
        let data = transcript_legacy_result(db, &row.get_item("id")?, uid)?;
        if data.is_none() {
            return Err(PyErr::from_value(
                app.call_method1("HTTPException", (404, media.getattr("GONE")?))?,
            ));
        }
        Ok((true, json_decode(&data.get_item("legacy_result")?)?))
    } else {
        Ok((
            false,
            media.call_method1("path", (uid, row.get_item("result_media_id")?))?,
        ))
    }
}

#[pyfunction]
fn recording_read_result<'py>(file: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = file.py();
    match file.call_method0("read_bytes") {
        Err(err) if err.is_instance_of::<PyOSError>(py) => {
            let app = service(py, true)?;
            let refusal = if err.is_instance_of::<PyFileNotFoundError>(py) {
                (404, app.getattr("media")?.getattr("GONE")?)
            } else {
                (503, app.getattr("forms")?.getattr("STORAGE")?)
            };
            Err(PyErr::from_value(
                app.call_method1("HTTPException", refusal)?,
            ))
        }
        data => json_decode(&data?),
    }
}

#[pyfunction]
pub(super) fn speech_read_part<'py>(
    job: &Obj<'py>,
    index: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let Some(part) = speech_current_part(job, index)? else {
        return Err(PyErr::from_value(error.call1((
            404,
            obj!(job.py(),"code"=>"gone",
            "message"=>"этой части нет — слушайте готовую озвучку"),
        ))?));
    };
    Ok(part)
}

#[pyfunction]
fn speech_output_part<'py>(file: &Obj<'py>, spec: Option<&str>) -> PyResult<Part<'py>> {
    let py = file.py();
    let data = match file.call_method0("read_bytes") {
        Err(err) if err.is_instance_of::<PyFileNotFoundError>(py) => {
            return Err(failure(
                &service(py, false)?,
                404,
                "gone",
                "этой части нет — слушайте готовую озвучку",
            )?);
        }
        other => other?,
    };
    speech_part(data.cast()?, file.getattr("suffix")?.extract()?, spec)
}

#[pyfunction]
pub(super) fn speech_preview_failure(uid: i64, error: &Obj<'_>, probe: bool) -> PyResult<()> {
    let py = error.py();
    let app = py.import(if probe { "voices" } else { "speeches" })?;
    let limit = app.getattr(if probe {
        "PROBE_BUDGET_SEC"
    } else {
        "SAY_BUDGET_SEC"
    })?;
    let logger = app.getattr("log")?;
    if error.is_instance_of::<PyTimeoutError>() {
        let (title, ending) = if probe {
            (
                "проба голоса",
                " — возможно, карта занята; попробуйте пробу позже",
            )
        } else {
            ("фраза разговора", "")
        };
        logger.call_method1(
            "info",
            (
                format!("пользователь %d: {title} — дольше %d с"),
                uid,
                &limit,
            ),
        )?;
        return Err(failure(
            &app,
            504,
            "timeout",
            format!("служба озвучки не ответила за {limit} с{ending}"),
        )?);
    }
    if error.is_instance(&app.getattr("speech")?.getattr("Busy")?)? {
        if probe {
            return Err(failure(
                &app,
                503,
                "busy",
                "карта занята — попробуйте пробу позже",
            )?);
        }
        logger.call_method1(
            "info",
            ("пользователь %d: фраза разговора — карта занята", uid),
        )?;
        return Err(failure(
            &app,
            503,
            "card",
            "карта занята — ответ остался текстом",
        )?);
    }
    if !probe {
        logger.call_method1(
            "info",
            ("пользователь %d: фраза разговора — отказ службы", uid),
        )?;
    }
    Err(failure(
        &app,
        502,
        if probe { "gateway" } else { "speech" },
        error.str()?,
    )?)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(audio_dispatch_next, m)?)?;
    m.add_function(wrap_pyfunction!(audio_retry_card, m)?)?;
    m.add_function(wrap_pyfunction!(audio_job_error, m)?)?;
    m.add_function(wrap_pyfunction!(audio_cancel_item, m)?)?;
    m.add_function(wrap_pyfunction!(media_trash_item, m)?)?;
    m.add_function(wrap_pyfunction!(recording_request, m)?)?;
    m.add_function(wrap_pyfunction!(recording_reserve, m)?)?;
    m.add_function(wrap_pyfunction!(recording_recheck, m)?)?;
    m.add_function(wrap_pyfunction!(recording_measured, m)?)?;
    m.add_function(wrap_pyfunction!(recording_length, m)?)?;
    m.add_function(wrap_pyfunction!(recording_read_source, m)?)?;
    m.add_function(wrap_pyfunction!(recording_read_result, m)?)?;
    m.add_function(wrap_pyfunction!(speech_read_part, m)?)?;
    m.add_function(wrap_pyfunction!(speech_output_part, m)?)?;
    m.add_function(wrap_pyfunction!(speech_preview_failure, m)?)?;
    Ok(())
}
