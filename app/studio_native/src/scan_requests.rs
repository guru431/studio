//! Временный захват слота OCR и завершение очередей документов.
use crate::{
    audio_execution::transcript_chat_file,
    document_jobs::{document_stop_tasks, scan_attachment_view, scan_files, scan_to_chat},
    document_queues::document_take_job,
    scan_history::{document_stop_waiting, scan_restore_queue},
    scan_lifecycle::{document_model, document_pending_tasks, scan_header, scan_leased},
    scan_updates::{scan_chat_attachment, scan_purge_record},
    sqlite::{Db, Obj},
    translation_history::translation_restore_queue,
    translation_intake::fail,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFrozenSet, PySet, PyTuple};

type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

// Ограничения запроса, запустившего очередь, неприменимы к следующим заданиям.
pub(super) fn start_queue(py: Python<'_>) -> PyResult<()> {
    let empty = PyFrozenSet::new(py, std::iter::empty::<i64>())?;
    py.import("lock_policy")?
        .getattr("RESTRICTED")?
        .call_method1("set", (empty,))?;
    Ok(())
}

/// У распознавания одна очередь на владельца. У перевода отдельные очереди
/// текста и файлов. Активную задачу нельзя снять при выходе старого раннера.
#[pyclass(module = "studio_native._core")]
pub(super) struct DocumentRunner {
    uid: i64,
    lane: Option<String>,
}

impl DocumentRunner {
    pub(super) fn finish(&self, py: Python<'_>) -> PyResult<()> {
        let app = py.import(self.service())?;
        let runners = app.getattr("RUNNERS")?;
        let key = if let Some(lane) = &self.lane {
            (self.uid, lane).into_pyobject(py)?.into_any()
        } else {
            self.uid.into_pyobject(py)?.into_any()
        };
        let task = app.getattr("asyncio")?.call_method0("current_task")?;
        if runners.call_method1("get", (&key,))?.is(&task) {
            runners.del_item(key)?;
        }
        Ok(())
    }

    fn service(&self) -> &'static str {
        if self.lane.is_some() {
            "translate"
        } else {
            "ocr"
        }
    }
}

#[pymethods]
impl DocumentRunner {
    #[new]
    pub(super) fn new(uid: i64, lane: Option<String>) -> Self {
        Self { uid, lane }
    }

    fn __enter__(slf: PyRef<'_, Self>) -> PyResult<PyRef<'_, Self>> {
        start_queue(slf.py())?;
        Ok(slf)
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    pub(super) fn __next__<'py>(&self, py: Python<'py>) -> PyResult<Option<Obj<'py>>> {
        let app = py.import(self.service())?;
        let (lane, reason) = if let Some(key) = &self.lane {
            (app.getattr("LANES")?.get_item(key)?, app.getattr("LOST")?)
        } else {
            (py.None().into_bound(py), app.getattr("INTERRUPTED")?)
        };
        document_take_job(
            &app.getattr("state")?.getattr("DB")?,
            self.uid,
            &lane,
            &app.getattr("JOBS")?,
            &app.getattr("_finish")?,
            &reason,
        )
    }

    fn __exit__(&self, _ty: &Obj<'_>, error: &Obj<'_>, _tb: &Obj<'_>) -> PyResult<()> {
        self.finish(error.py())
    }

    #[staticmethod]
    fn resume_scans(db: &Obj<'_>) -> PyResult<()> {
        let app = db.py().import("ocr")?;
        let users = scan_restore_queue(
            db,
            app.getattr("JOBS")?.cast()?,
            (
                app.getattr("_saved_source")?,
                app.getattr("Job")?,
                app.getattr("clock")?.getattr("NOW")?,
                app.getattr("operations")?.getattr("snapshot")?,
            ),
            &app.getattr("_finish")?,
            (
                app.getattr("CANCELLED")?.extract()?,
                app.getattr("NO_CONNECTION")?.extract()?,
            ),
            &app.getattr("HTTPException")?,
        )?;
        for uid in users.iter() {
            app.call_method1("kick", (uid,))?;
        }
        if !users.is_empty() {
            app.getattr("log")?.call_method1(
                "info",
                (
                    "распознавания: продолжены ждущие у %d пользователей",
                    users.len(),
                ),
            )?;
        }
        if app.getattr("LEASED")?.is_truthy()? {
            app.call_method0("settle_later")?;
        }
        Ok(())
    }

    #[staticmethod]
    fn resume_translations(db: &Obj<'_>) -> PyResult<()> {
        let py = db.py();
        let app = py.import("translate")?;
        let lanes = translation_restore_queue(
            db,
            &app.getattr("JOBS")?,
            (
                app.getattr("_saved_source")?,
                app.getattr("_photo_reader")?,
                app.getattr("Job")?,
                app.getattr("clock")?.getattr("NOW")?,
            ),
            &app.getattr("_finish")?,
            &app.getattr("lane_of")?,
            &app.getattr("HTTPException")?,
        )?;
        let operations = app.getattr("operations")?;
        for lane in lanes.iter() {
            let lane = lane.cast::<PyTuple>()?;
            let uid = lane.get_item(0)?;
            let binding = operations.call_method1("bind", (&uid,))?;
            binding.call_method0("__enter__")?;
            let started = app.call_method1("kick", lane);
            binding.call_method1("__exit__", (py.None(), py.None(), py.None()))?;
            started?;
        }
        if !lanes.is_empty() {
            app.getattr("log")?.call_method1(
                "info",
                ("переводы: продолжены ждущие в %d очередях", lanes.len()),
            )?;
        }
        Ok(())
    }
}

#[pyfunction]
pub(super) fn scan_upload_source<'py>(uid: i64, request: &Obj<'py>) -> PyResult<Triple<'py>> {
    let app = request.py().import("ocr")?;
    let selection = app
        .getattr("mcp_sections")?
        .call_method1("media_source_header", (request,))?;
    let headers = request.getattr("headers")?;
    let connection = scan_header(
        &headers,
        "x-studio-connection",
        &app.getattr("HTTPException")?,
    )?;
    app.call_method1(
        "_source",
        (uid, selection, connection, document_model(&headers)?),
    )?
    .extract()
}

#[pyfunction]
pub(super) fn scan_upload_pages<'py>(
    headers: &Obj<'py>,
) -> PyResult<(Option<u64>, Option<u64>, Obj<'py>)> {
    let error = headers.py().import("ocr")?.getattr("HTTPException")?;
    Ok((
        scan_header(headers, "x-studio-first-page", &error)?,
        scan_header(headers, "x-studio-last-page", &error)?,
        headers.call_method1("get", ("x-studio-pages", ""))?,
    ))
}

/// Для удаления не нужны распознанный текст, правки и координаты всех страниц.
#[pyfunction]
pub(super) fn scan_discard_files<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    sid: &Obj<'py>,
) -> PyResult<Option<Bound<'py, PySet>>> {
    let row = scan_purge_record(db, sid, uid)?;
    if row.is_none() {
        return Ok(None);
    }
    let pages = db.run(
        "SELECT media_id FROM scan_pages WHERE scan_id = ? AND media_id IS NOT NULL",
        (sid,),
    )?;
    let files = scan_files(&row, &pages)?;
    db.run("DELETE FROM scans WHERE id = ? AND user_id = ?", (sid, uid))?;
    Ok(Some(files))
}

#[pyfunction]
pub(super) fn scan_chat_input<'py>(
    uid: i64,
    sid: &Obj<'py>,
) -> PyResult<(String, Vec<u8>, Obj<'py>)> {
    let py = sid.py();
    let app = py.import("ocr")?;
    let row = app.call_method1("_readable", (uid, sid))?;
    app.getattr("mcp_sections")?
        .call_method1("require_media_share", (&row,))?;
    let pages = app.call_method1("_page_list", (sid,))?;
    let text = app.getattr("exports")?.call_method1("pages_md", (pages,))?;
    let limit = app
        .getattr("documents")?
        .getattr("TEXT_MAX_CHARS")?
        .extract()?;
    match scan_to_chat(row.get_item("name")?.extract()?, text.extract()?, limit) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => fail(
            &app.getattr("HTTPException")?,
            413,
            "too_big",
            e.value(py).str()?.extract()?,
        ),
        output => {
            let (name, data) = output?;
            Ok((name, data, text))
        }
    }
}

#[pyfunction]
pub(super) fn document_chat_file<'py>(
    db: &Obj<'py>,
    uid: i64,
    file: Triple<'py>,
    transcript: Option<&Obj<'py>>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = db.py();
    let id = py.import("uuid")?.call_method0("uuid4")?.getattr("hex")?;
    let now = py.import("clock")?.call_method0("NOW")?;
    let tokens = py.import("chat")?.getattr("estimate_tokens")?;
    if let Some(tid) = transcript {
        return transcript_chat_file(db, uid, tid, &id, file, &now, &tokens);
    }
    let (name, media, text) = file;
    scan_chat_attachment(
        db,
        &id,
        uid.into_pyobject(py)?.as_any(),
        &name,
        &media,
        &text,
        text.len()?.into_pyobject(py)?.as_any(),
        &now,
    )?;
    scan_attachment_view(&id, &name, &text, &media, &tokens)
}

// Пока шлюз обрабатывает страницу, другие раннеры не освобождают слот.
// После ответа пользователь ждёт release, остальные могут занять слот заново.
#[pyclass(module = "studio_native._core")]
pub(super) struct ScanBorrow {
    key: String,
    uid: i64,
    #[pyo3(get)]
    pub(super) releasing: bool,
}

#[pymethods]
impl ScanBorrow {
    #[new]
    pub(super) fn new(key: String, uid: i64) -> Self {
        Self {
            key,
            uid,
            releasing: false,
        }
    }

    pub(super) fn __enter__(&self, py: Python<'_>) -> PyResult<()> {
        py.import("ocr")?
            .getattr("EXTERNAL")?
            .set_item(&self.key, self.uid)
    }

    pub(super) fn acquired(&self, conn: &Obj<'_>) -> PyResult<()> {
        conn.py()
            .import("ocr")?
            .getattr("LEASED")?
            .set_item(conn.getattr("base_url")?, conn)
    }

    fn __exit__(&mut self, _ty: &Obj<'_>, error: &Obj<'_>, _tb: &Obj<'_>) -> PyResult<()> {
        self.finish(error)
    }

    pub(super) fn released(&mut self, py: Python<'_>) -> PyResult<()> {
        py.import("ocr")?
            .getattr("RELEASING")?
            .call_method1("pop", (&self.key, py.None()))?;
        self.releasing = false;
        Ok(())
    }
}

impl ScanBorrow {
    pub(super) fn finish(&mut self, error: &Obj<'_>) -> PyResult<()> {
        let py = error.py();
        let app = py.import("ocr")?;
        app.getattr("EXTERNAL")?
            .call_method1("pop", (&self.key, py.None()))?;
        if !error.is_instance(&app.getattr("asyncio")?.getattr("CancelledError")?)? {
            app.getattr("RELEASING")?.set_item(&self.key, self.uid)?;
            self.releasing = true;
        }
        Ok(())
    }
}

#[pyfunction]
fn scan_settle_later(py: Python<'_>) -> PyResult<()> {
    let app = py.import("ocr")?;
    let pending = app.getattr("SETTLING")?;
    let task = app
        .getattr("asyncio")?
        .call_method1("create_task", (app.call_method0("_settle")?,))?;
    pending.call_method1("add", (&task,))?;
    task.call_method1("add_done_callback", (pending.getattr("discard")?,))?;
    Ok(())
}

#[pyfunction]
pub(super) fn scan_release_tasks(
    py: Python<'_>,
    uid: i64,
) -> PyResult<Option<(Bound<'_, PySet>, f64)>> {
    let app = py.import("ocr")?;
    if !scan_leased(app.getattr("LEASED")?.cast()?, uid)? {
        return Ok(None);
    }
    let pending = app.getattr("SETTLING")?;
    let mut tasks = PySet::empty(py)?;
    for task in pending.try_iter()? {
        let task = task?;
        if !task.call_method0("done")?.is_truthy()? {
            tasks.add(task)?;
        }
    }
    if tasks.is_empty() {
        app.call_method0("settle_later")?;
        tasks = pending.call_method0("copy")?.cast_into()?;
    }
    let retries = app.getattr("RELEASE_RETRIES")?.extract::<f64>()?;
    let timeout = app.getattr("RELEASE_TIMEOUT_SEC")?.extract::<f64>()?;
    let interval = app.getattr("RETRY_SEC")?.extract::<f64>()?;
    Ok(Some((tasks, (retries + 1.) * timeout + retries * interval)))
}

#[pyfunction]
pub(super) fn document_stop_running(
    py: Python<'_>,
    translation: bool,
    uid: Option<i64>,
) -> PyResult<Vec<Obj<'_>>> {
    let app = py.import(if translation { "translate" } else { "ocr" })?;
    let runners = app.getattr("RUNNERS")?;
    let tasks = if let Some(uid) = uid {
        let jobs = app.getattr("JOBS")?;
        document_stop_waiting(
            &app.getattr("state")?.getattr("DB")?,
            uid.into_pyobject(py)?.as_any(),
            translation,
            &jobs,
            &app.getattr("_finish")?,
            app.getattr("CANCELLED")?.extract()?,
        )?;
        document_stop_tasks(uid, jobs.cast()?, runners.cast()?, translation)?
    } else {
        let others = if translation {
            PyTuple::empty(py).into_any()
        } else {
            app.getattr("SETTLING")?
        };
        document_pending_tasks(runners.cast()?, &others)?
    };
    for task in &tasks {
        task.call_method0("cancel")?;
    }
    Ok(tasks)
}

#[pyfunction]
pub(super) fn scan_check_target(job: &Obj<'_>, session: Option<&Obj<'_>>) -> PyResult<()> {
    let app = job.py().import("ocr")?;
    let cleaner = app.getattr("cleaner_route")?;
    let external = match session {
        Some(session) => cleaner.call_method1("is_external_url", (session.getattr("url")?,))?,
        None => cleaner.call_method1("is_external", (job.getattr("conn")?,))?,
    };
    if external.is_truthy()?
        && app
            .call_method1("_private_scan", (job.getattr("id")?,))?
            .is_truthy()?
    {
        return Err(PyErr::from_value(
            app.call_method1("OcrError", (cleaner.getattr("OCR_PRIVATE")?,))?,
        ));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn scan_upload_error<'py>(error: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = error.py();
    let app = py.import("ocr")?;
    let (status, code) = if error.is_instance(&app.getattr("_Range")?)? {
        let maximum = app.getattr("ocr_render")?.getattr("PAGES_MAX")?;
        let detail = obj!(py, "code"=>"pages", "message"=>error.str()?, "pages"=>error.getattr("total")?, "max"=>maximum);
        return app.call_method1("HTTPException", (422, detail));
    } else if error.is_instance(&app.getattr("documents")?.getattr("DocumentError")?)? {
        (error.getattr("status")?.extract::<u16>()?, "upload")
    } else {
        let status = error.getattr("status")?.extract::<u16>()?;
        (status, if status == 415 { "format" } else { "scan" })
    };
    app.call_method1(
        "HTTPException",
        (status, obj!(py, "code"=>code, "message"=>error.str()?)),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<DocumentRunner>()?;
    m.add_function(wrap_pyfunction!(scan_upload_source, m)?)?;
    m.add_function(wrap_pyfunction!(scan_upload_pages, m)?)?;
    m.add_function(wrap_pyfunction!(scan_discard_files, m)?)?;
    m.add_function(wrap_pyfunction!(scan_chat_input, m)?)?;
    m.add_function(wrap_pyfunction!(document_chat_file, m)?)?;
    m.add_class::<ScanBorrow>()?;
    m.add_function(wrap_pyfunction!(scan_settle_later, m)?)?;
    m.add_function(wrap_pyfunction!(scan_release_tasks, m)?)?;
    m.add_function(wrap_pyfunction!(document_stop_running, m)?)?;
    m.add_function(wrap_pyfunction!(scan_check_target, m)?)?;
    m.add_function(wrap_pyfunction!(scan_upload_error, m)?)?;
    Ok(())
}
