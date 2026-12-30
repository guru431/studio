//! Перевод дорожки по группам, сохранение таймингов, ответы ASR и TTS.
use crate::{
    audio_jobs::dub_timing,
    audio_pipeline::dictation_fields,
    audio_transport::{dub_parameters, dub_translation},
    audio_wire::{asr_release, speech_audio_valid},
    narration::{dub_batches, dub_compact},
    speech_history::{speech_cached_limits, speech_store_limits},
    sqlite::Obj as V,
    subtitles::dub_cues,
    text::{numbered, parse_numbered},
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use std::collections::VecDeque;
type D<'py> = Bound<'py, PyDict>;
type Pair<'py> = (V<'py>, V<'py>);
type Triple<'py> = (V<'py>, V<'py>, V<'py>);
type Dictation<'py> = (Option<V<'py>>, Option<u64>, Option<V<'py>>);
type Lookup<'py> = (Option<V<'py>>, Option<V<'py>>, V<'py>);

#[pyclass]
struct DubbingText {
    groups: VecDeque<Vec<String>>,
    line: Option<usize>,
    texts: Vec<String>,
    #[pyo3(get)]
    translated: Vec<(u64, u64, String)>,
}

#[pymethods]
impl DubbingText {
    #[new]
    fn new(cues: &V<'_>, language: Option<&str>) -> PyResult<Self> {
        let mut groups = VecDeque::from(dub_batches(cues)?.extract::<Vec<Vec<String>>>()?);
        let mut texts = Vec::new();
        if language == Some("ru") {
            texts.extend(groups.drain(..).flatten());
        }
        Ok(Self {
            groups,
            line: None,
            texts,
            translated: Vec::new(),
        })
    }
    fn current(&self) -> Option<(String, bool)> {
        let lines = self.groups.front()?;
        Some(match self.line {
            None => (numbered(lines.clone()), true),
            Some(index) => (lines[index].clone(), false),
        })
    }
    fn append(&mut self, text: &str) -> PyResult<()> {
        let count = self
            .groups
            .front()
            .ok_or_else(|| PyValueError::new_err("unexpected translation"))?
            .len();
        // Невалидная нумерация сбрасывает только текущую группу.
        if let Some(line) = self.line {
            self.texts.push(text.to_owned());
            if line + 1 < count {
                self.line = Some(line + 1);
                return Ok(());
            }
        } else if let Some(lines) = parse_numbered(text, count) {
            self.texts.extend(lines);
        } else {
            self.line = Some(0);
            return Ok(());
        }
        self.line = None;
        self.groups.pop_front();
        Ok(())
    }
    fn finish(&self) -> PyResult<Vec<String>> {
        if !self.groups.is_empty() {
            return Err(PyValueError::new_err("incomplete translation"));
        }
        Ok(self.texts.clone())
    }

    fn next_shortening(
        &mut self,
        cues: &V<'_>,
        limit: usize,
        render: &V<'_>,
        error: &V<'_>,
    ) -> PyResult<Option<(String, Option<String>)>> {
        if !self.groups.is_empty() || self.texts.len() != cues.len()? {
            return Err(PyValueError::new_err("incomplete translation"));
        }
        while let Some(text) = self.texts.get(self.translated.len()) {
            let cue = cues.get_item(self.translated.len())?;
            let start = cue.get_item(0)?.extract::<u64>()?;
            let end = cue.get_item(1)?.extract::<u64>()?;
            let span = end
                .checked_sub(start)
                .ok_or_else(|| PyValueError::new_err("invalid timing"))?;
            let (line, task, prompt) = dubbing_line(text, span, limit, render, error)?;
            self.translated.push((start, end, line));
            if let Some(task) = task {
                return Ok(Some((task, prompt)));
            }
        }
        Ok(None)
    }

    fn accept_shortening(&mut self, text: &str) -> PyResult<()> {
        let (_, _, line) = self
            .translated
            .last_mut()
            .ok_or_else(|| PyValueError::new_err("missing cue"))?;
        *line = dub_compact(line, text);
        Ok(())
    }
}

/// Путь попадает в список уборки до первой записи в файл. Обрыв любой стадии
/// оставляет вызывающей стороне полный набор временных файлов.
#[pyclass(module = "studio_native._core")]
struct DubbingWork {
    job: Py<PyAny>,
    store: Py<PyAny>,
    #[pyo3(get)]
    paths: Py<PyList>,
}

#[pymethods]
impl DubbingWork {
    #[new]
    fn new(py: Python<'_>, job: Py<PyAny>, store: Py<PyAny>) -> Self {
        Self {
            job,
            store,
            paths: PyList::empty(py).unbind(),
        }
    }

    fn temporary<'py>(&self, py: Python<'py>, suffix: &str) -> PyResult<V<'py>> {
        let path = py.import("audio")?.call_method1("temp", (suffix,))?;
        self.paths.bind(py).append(&path)?;
        Ok(path)
    }

    fn stage(&self, py: Python<'_>, label: &str) -> PyResult<()> {
        let job = self.job.bind(py);
        job.setattr("stage", label)?;
        job.setattr("stage_at", py.import("clock")?.call_method0("NOW")?)?;
        self.store.bind(py).call1((job,))?;
        Ok(())
    }

    fn output<'py>(
        &self,
        source: &V<'py>,
        subtitles: &V<'py>,
        sounds: &V<'py>,
        duration: f64,
        vot: bool,
        timings: &V<'py>,
    ) -> PyResult<Triple<'py>> {
        let py = source.py();
        let output = self.temporary(py, ".mp4")?;
        let options = self.job.bind(py).getattr("dubbing")?;
        let (inputs, settings) =
            dubbing_output(source, subtitles, sounds, duration, &options, vot, timings)?;
        Ok((output, inputs.into_any(), settings.into_any()))
    }
}

const TOO_MANY: &str = "Разделите запись на фрагменты до 80 реплик";

#[pyfunction]
fn dubbing_cues(
    segments: &V<'_>,
    duration: f64,
    maximum: usize,
    error: &V<'_>,
) -> PyResult<Vec<(u64, u64, String)>> {
    let cues = dub_cues(segments, duration, maximum)?;
    if cues.is_empty() {
        return Err(PyErr::from_value(error.call1((TOO_MANY,))?));
    }
    Ok(cues)
}

#[pyfunction]
fn dubbing_line(
    text: &str,
    span: u64,
    limit: usize,
    render: &V<'_>,
    error: &V<'_>,
) -> PyResult<(String, Option<String>, Option<String>)> {
    let result = dub_translation(text, span, limit, render)?;
    if result.0.is_empty() {
        return Err(PyErr::from_value(error.call1((TOO_MANY,))?));
    }
    Ok(result)
}

#[pyfunction]
fn dubbing_add_sound(
    sounds: &Bound<'_, PyList>,
    timings: &Bound<'_, PyList>,
    path: &V<'_>,
    cue: (u64, u64, Option<u64>),
    length: f64,
    error: &V<'_>,
) -> PyResult<()> {
    let Some(timing) = dub_timing(path.py(), cue.0, cue.1, cue.2, length)? else {
        return Err(PyErr::from_value(error.call0()?));
    };
    timings.append(timing)?;
    sounds.append(path)
}

#[pyfunction]
fn dubbing_output<'py>(
    source: &V<'py>,
    subtitles: &V<'py>,
    sounds: &V<'py>,
    duration: f64,
    options: &V<'py>,
    vot: bool,
    timings: &V<'py>,
) -> PyResult<(Bound<'py, PyList>, D<'py>)> {
    let sources = PyList::new(source.py(), [source, subtitles])?;
    sources.call_method1("extend", (sounds,))?;
    Ok((sources, dub_parameters(duration, options, vot, timings)?))
}

#[pyfunction]
fn dictation_input<'py>(
    fields: &D<'py>,
    languages: &V<'py>,
    error: &V<'py>,
) -> PyResult<Dictation<'py>> {
    let py = fields.py();
    match dictation_fields(fields, languages) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => Err(PyErr::from_value(
            error.call1((422, obj!(py,"code"=>"input","message"=>e.value(py).str()?)))?,
        )),
        result => result,
    }
}

#[pyfunction]
fn dictation_source<'py>(
    uid: i64,
    dialog: &V<'py>,
    chat: &V<'py>,
    resolve: &V<'py>,
    refuse: &V<'py>,
) -> PyResult<Pair<'py>> {
    let py = dialog.py();
    let (conn, model): Pair = resolve
        .call1((uid, "dictation", py.None(), py.None()))?
        .extract()?;
    refuse.call((uid, dialog, &conn), Some(&obj!(py,"chat_id"=>chat)))?;
    Ok((conn, model))
}

#[pyfunction]
fn dictation_deadline(
    conn: &V<'_>,
    model: &V<'_>,
    options: &V<'_>,
    now: &V<'_>,
    budget: f64,
) -> PyResult<Option<f64>> {
    if asr_release(conn, model, options, true)? {
        Ok(Some(now.call0()?.extract::<f64>()? + budget))
    } else {
        Ok(None)
    }
}

#[pyfunction]
fn speech_limit_lookup<'py>(
    conn: &V<'py>,
    model: &V<'py>,
    options: &V<'py>,
    cache: &D<'py>,
    timing: (V<'py>, f64),
    factory: &V<'py>,
    duration: &V<'py>,
) -> PyResult<Lookup<'py>> {
    let fallback = factory.call1((duration,))?;
    let configured = options
        .call1((conn, "transcribe", model))?
        .call_method1("get", ("max_audio_seconds",))?;
    let (key, cached) = speech_cached_limits(
        conn,
        &configured,
        cache,
        timing.0.call0()?.extract()?,
        timing.1,
        factory,
        &fallback,
    )?;
    Ok((key, cached, fallback))
}

#[pyfunction]
fn speech_limit_result<'py>(
    cache: &D<'py>,
    key: &V<'py>,
    reply: &V<'py>,
    decode: &V<'py>,
    minimum: i64,
    limits: Pair<'py>,
    now: &V<'py>,
) -> PyResult<V<'py>> {
    let py = cache.py();
    let status = reply.getattr("status_code")?.extract()?;
    let body = if status == 200 {
        decode.call1((reply,))?
    } else {
        py.None().into_bound(py)
    };
    speech_store_limits(
        cache,
        key,
        status,
        &body,
        minimum,
        &limits.0,
        &limits.1,
        now.call0()?.extract()?,
    )
}

#[pyfunction]
fn speech_gateway_reply<'py>(
    reply: &V<'py>,
    conn: &V<'py>,
    upstream: &V<'py>,
    errors: Triple<'py>,
) -> PyResult<V<'py>> {
    let (busy, bad, error) = errors;
    let status = reply.getattr("status_code")?;
    if status.eq(503)? {
        let message = upstream.call_method1("message", (reply,))?;
        let message = if message.is_truthy()? {
            message
        } else {
            PyString::new(reply.py(), "карта занята").into_any()
        };
        return Err(PyErr::from_value(busy.call1((message,))?));
    }
    if !status.eq(200)? {
        let kind = if status.eq(400)? { bad } else { error };
        return Err(PyErr::from_value(kind.call1((
            upstream.call_method1("gateway_error", (reply, conn))?,
        ))?));
    }
    Ok(reply.clone())
}

#[pyfunction]
fn speech_preset_list<'py>(conn: &V<'py>, model: &V<'py>, options: &V<'py>) -> PyResult<V<'py>> {
    let empty = PyDict::new(conn.py());
    if conn.getattr("kind")?.eq("openai")? && !conn.getattr("s06")?.is_truthy()? {
        options
            .call1((conn, "speech", model))?
            .call_method1("get", ("voices", empty))
    } else {
        Ok(empty.into_any())
    }
}

#[pyfunction]
fn speech_sound<'py>(reply: &V<'py>, mime: &V<'py>, error: &V<'py>) -> PyResult<Pair<'py>> {
    let content = reply.getattr("content")?;
    if !speech_audio_valid(&content, &reply.getattr("headers")?)? {
        return Err(PyErr::from_value(
            error.call1(("служба озвучки не вернула звук",))?,
        ));
    }
    Ok((content, mime.clone()))
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<DubbingText>()?;
    m.add_class::<DubbingWork>()?;
    m.add_function(wrap_pyfunction!(dubbing_cues, m)?)?;
    m.add_function(wrap_pyfunction!(dubbing_line, m)?)?;
    m.add_function(wrap_pyfunction!(dubbing_add_sound, m)?)?;
    m.add_function(wrap_pyfunction!(dubbing_output, m)?)?;
    m.add_function(wrap_pyfunction!(dictation_input, m)?)?;
    m.add_function(wrap_pyfunction!(dictation_source, m)?)?;
    m.add_function(wrap_pyfunction!(dictation_deadline, m)?)?;
    m.add_function(wrap_pyfunction!(speech_limit_lookup, m)?)?;
    m.add_function(wrap_pyfunction!(speech_limit_result, m)?)?;
    m.add_function(wrap_pyfunction!(speech_gateway_reply, m)?)?;
    m.add_function(wrap_pyfunction!(speech_preset_list, m)?)?;
    m.add_function(wrap_pyfunction!(speech_sound, m)?)?;
    Ok(())
}
