//! Порядок озвучки фраз и завершение заданий очереди после уборки временных файлов.
use crate::{
    audio_dispatch::{speech_piece, speech_plan},
    narration::speech_capacity,
    phrases::speech_phrases,
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Outcome<'py> = (Obj<'py>, Obj<'py>, Bound<'py, PyDict>);

#[pyclass(module = "studio_native._core")]
pub(super) struct SpeechParts {
    #[pyo3(get)]
    pub(super) local: bool,
    phrases: std::vec::IntoIter<String>,
    total: usize,
}

#[pymethods]
impl SpeechParts {
    #[new]
    pub(super) fn new(job: &Obj<'_>, tool: &Obj<'_>) -> PyResult<Self> {
        let app = job.py().import("speeches")?;
        let source = job.getattr("mcp_source")?;
        let conn = job.getattr("conn")?;
        let phrase = app.getattr("PHRASE_MAX")?.extract()?;
        let (local, pieces) = if source.is_truthy()? {
            let max = if source.call_method1("get", ("voice_id",))?.is_truthy()? {
                phrase
            } else {
                app.getattr("TEXT_MAX")?.extract()?
            };
            let limit = speech_capacity(tool, max);
            (
                false,
                speech_phrases(job.getattr("text")?.extract()?, limit)?,
            )
        } else {
            if conn.is_none() {
                return Err(PyErr::from_value(app.call_method1(
                    "JobError",
                    ("подключение раздела удалено из профиля",),
                )?));
            }
            let speech = app.getattr("speech")?;
            let presets = speech.call_method1("preset_voices", (conn, job.getattr("model")?))?;
            speech_plan(
                job,
                &presets,
                phrase,
                app.getattr("EXTERNAL_MAX")?.extract()?,
                speech.getattr("SILERO_PHRASE_MAX")?.extract()?,
            )?
        };
        Ok(Self {
            local,
            total: pieces.len(),
            phrases: pieces.into_iter(),
        })
    }

    pub(super) fn next_piece(
        &mut self,
        job: &Obj<'_>,
    ) -> PyResult<Option<(String, String, usize)>> {
        let app = job.py().import("speeches")?;
        if self.total == self.phrases.len() {
            job.setattr("stage_at", app.getattr("clock")?.call_method0("NOW")?)?;
        }
        let Some(piece) = self.phrases.next() else {
            return Ok(None);
        };
        let number = self.total - self.phrases.len();
        let label = speech_piece(job, number, self.total)?;
        app.call_method1("_store", (job,))?;
        Ok(Some((piece, label, number)))
    }
}

#[pyfunction]
pub(super) fn speech_join_parts<'py>(
    job: &Obj<'py>,
    temporary: &Obj<'py>,
) -> PyResult<(Bound<'py, PyList>, Obj<'py>)> {
    let files = job.getattr("files")?.cast_into::<PyList>()?;
    let out = temporary.call1((".mp3",))?;
    let count = files.len();
    files.append(&out)?;
    Ok((files.get_slice(0, count), out))
}

#[pyfunction]
pub(super) fn audio_complete_job<'py>(
    job: &Obj<'py>,
    outcome: Outcome<'py>,
    recording: bool,
) -> PyResult<Obj<'py>> {
    let py = job.py();
    let app = py.import(if recording { "transcripts" } else { "speeches" })?;
    let id = job.getattr("id")?;
    let (state, detail, extra) = outcome;
    let dropped = app.call_method("_finish", (&id, state, detail), Some(&extra))?;
    app.getattr("JOBS")?.call_method1("pop", (id, py.None()))?;
    Ok(dropped)
}

#[pyfunction]
pub(super) fn speech_post_failure<'py>(conn: &Obj<'py>, error: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = conn.py();
    let app = py.import("speech")?;
    let http = app.getattr("httpx")?;
    let message = if error.is_instance(&http.getattr("TimeoutException")?)? {
        "служба речи не ответила вовремя"
            .into_pyobject(py)?
            .into_any()
    } else if error.is_instance(&http.getattr("HTTPError")?)? {
        format!("служба речи недоступна: {}", error.get_type().name()?)
            .into_pyobject(py)?
            .into_any()
    } else {
        app.getattr("upstream")?
            .call_method1("refused_words", (error, conn))?
    };
    app.call_method1("SpeechError", (message,))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<SpeechParts>()?;
    m.add_function(wrap_pyfunction!(speech_join_parts, m)?)?;
    m.add_function(wrap_pyfunction!(audio_complete_job, m)?)?;
    m.add_function(wrap_pyfunction!(speech_post_failure, m)?)?;
    Ok(())
}
