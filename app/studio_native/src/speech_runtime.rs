//! Рабочие данные и завершение заданий речи. Итог публикуется после удаления временных файлов.
use crate::{
    audio_lifecycle::audio_job_error, recording_operations::recording_discard,
    speech_records::transcript_stem, sqlite::Obj,
};
use pyo3::class::{PyTraverseError, PyVisit};
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyclass(module = "studio_native._core", get_all, set_all)]
struct SpeechJob {
    id: String,
    user_id: i64,
    conn: Py<PyAny>,
    model: String,
    voice: String,
    text: String,
    stage: String,
    stage_at: f64,
    task: Option<Py<PyAny>>,
    by_user: bool,
    files: Py<PyList>,
    ready: usize,
    language: Option<String>,
    mcp_source: Option<Py<PyAny>>,
}

#[pymethods]
impl SpeechJob {
    #[new]
    #[allow(clippy::too_many_arguments)]
    #[pyo3(signature=(id, user_id, conn, model, voice, text, stage="готовлю", stage_at=0.0, task=None,
        by_user=false, files=None, ready=0, language=None, mcp_source=None))]
    fn new(
        py: Python<'_>,
        id: String,
        user_id: i64,
        conn: Py<PyAny>,
        model: String,
        voice: String,
        text: String,
        stage: &str,
        stage_at: f64,
        task: Option<Py<PyAny>>,
        by_user: bool,
        files: Option<Py<PyList>>,
        ready: usize,
        language: Option<String>,
        mcp_source: Option<Py<PyAny>>,
    ) -> Self {
        Self {
            id,
            user_id,
            conn,
            model,
            voice,
            text,
            stage: stage.to_owned(),
            stage_at,
            task,
            by_user,
            files: files.unwrap_or_else(|| PyList::empty(py).unbind()),
            ready,
            language,
            mcp_source,
        }
    }

    fn release_photo(&self, options: &Obj<'_>) -> PyResult<bool> {
        options
            .call_method1("get", (&self.conn, "speech", &self.model))?
            .call_method1("get", ("release_photo",))?
            .is_truthy()
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.conn)?;
        visit.call(&self.task)?;
        visit.call(&self.files)?;
        visit.call(&self.mcp_source)
    }

    fn __clear__(&mut self) {
        self.task = None;
    }
}

#[pyclass(module = "studio_native._core", get_all, set_all)]
struct TranscriptJob {
    id: String,
    user_id: i64,
    conn: Py<PyAny>,
    model: String,
    source_media_id: Option<String>,
    language: Option<String>,
    listen_media_id: Option<String>,
    mcp_source: Option<Py<PyAny>>,
    files: Py<PyList>,
    minutes_kind: String,
    dubbing: Option<Py<PyAny>>,
    part: String,
    stage: String,
    stage_at: f64,
    task: Option<Py<PyAny>>,
    by_user: bool,
}

#[pymethods]
impl TranscriptJob {
    #[new]
    #[allow(clippy::too_many_arguments)]
    #[pyo3(signature=(id, user_id, conn, model, source_media_id, language=None, listen_media_id=None,
        mcp_source=None, files=None, minutes_kind="", dubbing=None, part="", stage="готовлю запись",
        stage_at=0.0, task=None, by_user=false))]
    fn new(
        py: Python<'_>,
        id: String,
        user_id: i64,
        conn: Py<PyAny>,
        model: String,
        source_media_id: Option<String>,
        language: Option<String>,
        listen_media_id: Option<String>,
        mcp_source: Option<Py<PyAny>>,
        files: Option<Py<PyList>>,
        minutes_kind: &str,
        dubbing: Option<Py<PyAny>>,
        part: &str,
        stage: &str,
        stage_at: f64,
        task: Option<Py<PyAny>>,
        by_user: bool,
    ) -> Self {
        Self {
            id,
            user_id,
            conn,
            model,
            source_media_id,
            language,
            listen_media_id,
            mcp_source,
            files: files.unwrap_or_else(|| PyList::empty(py).unbind()),
            minutes_kind: minutes_kind.to_owned(),
            dubbing,
            part: part.to_owned(),
            stage: stage.to_owned(),
            stage_at,
            task,
            by_user,
        }
    }

    fn playback_name(&self, raw: &Obj<'_>) -> PyResult<Option<String>> {
        let app = raw.py().import("transcripts")?;
        if !raw.is_truthy()? {
            return Err(PyErr::from_value(
                app.call_method1("JobError", ("в записи не распознано ни слова",))?,
            ));
        }
        if self.listen_media_id.as_ref().is_some_and(|s| !s.is_empty()) {
            return Ok(None);
        }
        let name = app
            .call_method1("_row", (self.user_id, &self.id))?
            .get_item("name")?;
        Ok(Some(format!("{}.mp3", transcript_stem(name.extract()?))))
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.conn)?;
        visit.call(&self.task)?;
        visit.call(&self.files)?;
        visit.call(&self.mcp_source)?;
        visit.call(&self.dubbing)
    }

    fn __clear__(&mut self) {
        self.task = None;
    }
}

#[pyclass(module = "studio_native._core")]
pub(super) struct AudioExecution {
    job: Py<PyAny>,
    recording: bool,
    #[pyo3(get, set)]
    pub(super) outcome: Py<PyAny>,
}

#[pymethods]
impl AudioExecution {
    #[new]
    pub(super) fn new(job: &Obj<'_>) -> PyResult<Self> {
        let py = job.py();
        let recording = job.is_instance_of::<TranscriptJob>();
        let app = py.import(if recording { "transcripts" } else { "speeches" })?;
        let outcome = ("error", app.getattr("INTERRUPTED")?, PyDict::new(py)).into_pyobject(py)?;
        Ok(Self {
            job: job.clone().unbind(),
            recording,
            outcome: outcome.into_any().unbind(),
        })
    }

    fn __enter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn speech_saved(&mut self, media_id: &Obj<'_>, duration: &Obj<'_>) -> PyResult<()> {
        let py = media_id.py();
        let extra = obj!(py, "media_id"=>media_id, "duration"=>duration);
        self.outcome = ("done", "готово", extra)
            .into_pyobject(py)?
            .into_any()
            .unbind();
        Ok(())
    }

    pub(super) fn discard<'py>(&self, copy: &Obj<'py>) -> PyResult<Bound<'py, PyList>> {
        let py = copy.py();
        let done = self.outcome.bind(py).get_item(0)?.eq("done")?;
        recording_discard(done, copy, &self.job.bind(py).getattr("files")?)
    }

    pub(super) fn __exit__(
        &mut self,
        _ty: &Obj<'_>,
        err: &Obj<'_>,
        _tb: &Obj<'_>,
    ) -> PyResult<bool> {
        let py = err.py();
        let job = self.job.bind(py);
        if !self.recording {
            job.setattr("text", "")?;
        }
        if err.is_none() {
            return Ok(false);
        }
        if err.is_instance_of::<PyException>() {
            self.outcome = audio_job_error(job, err, self.recording)?
                .into_pyobject(py)?
                .into_any()
                .unbind();
            return Ok(true);
        }
        // Остановка службы не должна превращаться в отмену отдельной записи.
        if !err.is_instance(&py.import("asyncio")?.getattr("CancelledError")?)?
            || !job.getattr("by_user")?.is_truthy()?
        {
            return Ok(false);
        }
        self.outcome = ("cancelled", "отменено", PyDict::new(py))
            .into_pyobject(py)?
            .into_any()
            .unbind();
        if self.recording {
            let prefix: String = job
                .getattr("id")?
                .extract::<&str>()?
                .chars()
                .take(8)
                .collect();
            py.import("transcripts")?
                .getattr("log")?
                .call_method1("info", ("расшифровка %s: отменена", prefix))?;
        }
        Ok(true)
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.job)?;
        visit.call(&self.outcome)
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<SpeechJob>()?;
    m.add_class::<TranscriptJob>()?;
    m.add_class::<AudioExecution>()
}
