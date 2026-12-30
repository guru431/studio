//! Конечное состояние задания OCR или перевода. Остановка раннера остаётся
//! исключением asyncio, отмена пользователем завершает только один документ.
use crate::document_dispatch::document_start_job;
use crate::document_jobs::translation_scan_stage;
use crate::scan_lifecycle::document_pause;
use crate::scan_processing::scan_publish;
use crate::scan_updates::scan_job_detail;
use crate::sqlite::Obj;
use crate::translation_updates::{translation_job_detail, translation_scan_progress};
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyString;

fn stage_detail<'py>(db: &Obj<'py>, job: &Obj<'py>, scan: bool) -> PyResult<()> {
    let update = if scan {
        scan_job_detail
    } else {
        translation_job_detail
    };
    update(db, &job.getattr("stage")?, &job.getattr("id")?)
}

#[pyfunction]
pub(super) fn document_wait<'py>(
    db: &Obj<'py>,
    job: &Obj<'py>,
    waited: Option<(f64, f64)>,
    scan: bool,
) -> PyResult<(Obj<'py>, (f64, f64))> {
    let py = db.py();
    let app = py.import(if scan { "ocr" } else { "translate" })?;
    let now = app.getattr("clock")?.call_method0("NOW")?.extract()?;
    let held = !scan
        && app
            .getattr("ocr")?
            .call_method1("holding", (job.getattr("user_id")?, job.getattr("id")?))?
            .is_truthy()?;
    let limit = app.getattr("WAIT_MAX_SEC")?.extract()?;
    let outcome = match document_pause(job, waited, now, held, limit) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            let error = if scan {
                app.getattr("OcrError")?
            } else {
                app.getattr("translate_text")?.getattr("TranslateError")?
            };
            return Err(PyErr::from_value(error.call1((e.value(py).str()?,))?));
        }
        result => result?,
    };
    stage_detail(db, job, scan)?;
    Ok(outcome)
}

#[pyfunction]
pub(super) fn document_resume_stage<'py>(
    db: &Obj<'py>,
    job: &Obj<'py>,
    stage: &Obj<'py>,
    scan: bool,
) -> PyResult<()> {
    if job.getattr("cancel")?.is_truthy()? {
        let app = db.py().import(if scan { "ocr" } else { "translate" })?;
        return Err(PyErr::from_value(app.call_method0("_Cancelled")?));
    }
    job.setattr("stage", stage)?;
    stage_detail(db, job, scan)
}

#[pyfunction]
pub(super) fn translation_waiting_scan<'py>(
    db: &Obj<'py>,
    job: &Obj<'py>,
    sid: &Obj<'py>,
) -> PyResult<bool> {
    let py = db.py();
    let app = py.import("translate")?;
    let scan = translation_scan_progress(db, sid, &job.getattr("user_id")?)?;
    let stage = translation_scan_stage(
        &scan,
        sid,
        &app.getattr("ocr")?.getattr("progress")?,
        app.getattr("SCAN_FAILED")?.extract()?,
        app.getattr("SCANNING")?.extract()?,
    );
    let stage = match stage {
        Ok(Some(stage)) => stage,
        Ok(None) => return Ok(false),
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            return Err(PyErr::from_value(
                app.getattr("translate_text")?
                    .call_method1("TranslateError", (e.value(py).str()?,))?,
            ));
        }
        Err(e) => return Err(e),
    };
    if !job.getattr("stage")?.eq(&stage)? {
        job.setattr("stage", stage)?;
        stage_detail(db, job, false)?;
    }
    Ok(true)
}

#[pyclass(module = "studio_native._core")]
pub(super) struct DocumentExecution {
    job: Py<PyAny>,
    scan: bool,
    #[pyo3(set)]
    pub(super) result: Option<Py<PyAny>>,
}

#[pymethods]
impl DocumentExecution {
    #[new]
    pub(super) fn new(job: Py<PyAny>, scan: bool) -> Self {
        Self {
            job,
            scan,
            result: None,
        }
    }

    fn __enter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    pub(super) fn start_scan(&self, db: &Obj<'_>, row: &Obj<'_>, now: f64) -> PyResult<bool> {
        let job = self.job.bind(db.py());
        job.setattr("stage", "готовлю страницы")?;
        job.setattr("stage_at", now)?;
        document_start_job(db, job, false)?;
        Ok(!row.get_item("layer_prior")?.is_none())
    }

    fn __exit__(&self, _ty: &Obj<'_>, error: &Obj<'_>, _tb: &Obj<'_>) -> PyResult<bool> {
        self.finish(error)
    }
}

impl DocumentExecution {
    pub(super) fn finish(&self, error: &Obj<'_>) -> PyResult<bool> {
        let py = error.py();
        let job = self.job.bind(py);
        let app = py.import(if self.scan { "ocr" } else { "translate" })?;
        let id = job.getattr("id")?;
        let code: String = id.extract::<&str>()?.chars().take(8).collect();
        let log = app.getattr("log")?;
        let none = py.None().into_bound(py);
        let result = self.result.as_ref().map_or(&none, |value| value.bind(py));
        let mut propagate = false;
        let (state, detail) = if error.is_none() {
            let mut detail = app.getattr("DONE")?;
            if !self.scan && result.is_truthy()? {
                detail = result.clone();
            }
            ("done", detail)
        } else if error.is_instance(&app.getattr("_Cancelled")?)? {
            if self.scan {
                log.call_method1("info", ("распознавание %s: отменено", &code))?;
            }
            ("cancelled", app.getattr("CANCELLED")?)
        } else if !error.is_instance_of::<PyException>() {
            // Не перехватываем остановку всего процесса или отмену asyncio.Task.
            propagate = true;
            if error.is_instance(&app.getattr("asyncio")?.getattr("CancelledError")?)?
                && job.getattr("stopped")?.is_truthy()?
            {
                if self.scan {
                    log.call_method1("info", ("распознавание %s: остановлено", &code))?;
                }
                ("cancelled", app.getattr("CANCELLED")?)
            } else {
                ("error", app.getattr("INTERRUPTED")?)
            }
        } else {
            let known = if self.scan {
                error.is_instance(&app.getattr("OcrError")?)?
                    || error.is_instance(&app.getattr("ocr_render")?.getattr("ScanError")?)?
                    || error.is_instance(&app.getattr("media")?.getattr("StorageError")?)?
            } else {
                error.is_instance(&app.getattr("translate_text")?.getattr("TranslateError")?)?
            };
            let cause = error.getattr("__cause__")?;
            let origin = if known && !self.scan && cause.is_truthy()? {
                &cause
            } else {
                error
            };
            let class = origin.get_type().getattr("__name__")?;
            let message = match (self.scan, known) {
                (true, true) => "распознавание %s: ошибка %s",
                (true, false) => "распознавание %s: сбой %s",
                _ => "перевод %s: ошибка %s",
            };
            log.call_method1(
                if known { "info" } else { "warning" },
                (message, &code, &class),
            )?;
            let reason = if known {
                error.str()?
            } else {
                PyString::new(py, &format!("сбой службы: {class}"))
            };
            ("error", reason.into_any())
        };
        if self.scan {
            let text = if state == "done" { result } else { &none };
            scan_publish(
                &app.getattr("state")?.getattr("DB")?,
                job,
                (PyString::new(py, state).into_any(), detail, text.clone()),
            )?;
        } else {
            app.call_method1("_finish", (&id, state, detail))?;
            let jobs = app.getattr("JOBS")?;
            if jobs.call_method1("get", (&id,))?.is(job) {
                jobs.del_item(&id)?;
            }
        }
        Ok(!propagate)
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(document_wait, m)?)?;
    m.add_function(wrap_pyfunction!(document_resume_stage, m)?)?;
    m.add_function(wrap_pyfunction!(translation_waiting_scan, m)?)?;
    m.add_class::<DocumentExecution>()
}
