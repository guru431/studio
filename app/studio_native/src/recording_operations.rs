//! Временные записи, параметры загрузки и публикация расшифровок.
use crate::{
    audio_history::transcript_detach,
    audio_transport::dub_upload,
    audio_updates::transcript_apply_edits,
    audio_wire::dub_locked,
    media::probe_seconds,
    recording_report::minutes_document,
    speech_history::{transcript_file_info, transcript_patch},
    speech_records::{transcript_attachment, transcript_ready},
    sqlite::Obj as V,
    transcript_actions::{checked, rename},
};
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::PathBuf;
use std::sync::Mutex;
type D<'py> = Bound<'py, PyDict>;
type Triple<'py> = (V<'py>, V<'py>, V<'py>);
type Upload<'py> = (String, String, Option<u64>, V<'py>);

fn fail<T>(error: &V<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
    Err(PyErr::from_value(error.call1((
        status,
        obj!(error.py(),"code"=>code,"message"=>message),
    ))?))
}

#[pyfunction]
fn recording_probe(data: &[u8], error: &V<'_>) -> PyResult<f64> {
    match probe_seconds(data) {
        None => Err(PyErr::from_value(error.call0()?)),
        Some(seconds) if seconds <= 0. => {
            Err(PyErr::from_value(error.call1(("в записи нет звука",))?))
        }
        Some(seconds) => Ok(seconds),
    }
}

#[pyfunction]
fn recording_clean_temp(folder: &V<'_>) -> PyResult<()> {
    let py = folder.py();
    folder.call_method(
        "mkdir",
        (),
        Some(&obj!(py,"parents"=>true,"exist_ok"=>true)),
    )?;
    let kwargs = obj!(py,"missing_ok"=>true);
    for file in folder.call_method0("iterdir")?.try_iter()? {
        file?.call_method("unlink", (), Some(&kwargs))?;
    }
    Ok(())
}

#[pyfunction]
fn recording_clear_worker(directory: &V<'_>, remove: &V<'_>) -> PyResult<()> {
    if directory.call_method0("exists")?.is_truthy()? {
        remove.call1((directory,))?;
    }
    directory.call_method(
        "mkdir",
        (),
        Some(&obj!(directory.py(),"mode"=>0o700,"parents"=>true)),
    )?;
    Ok(())
}

#[pyfunction]
fn recording_remove_temp(paths: &V<'_>, log: &V<'_>) -> PyResult<()> {
    let py = paths.py();
    let kwargs = obj!(py,"missing_ok"=>true);
    for path in paths.try_iter()? {
        if let Err(e) = path?.call_method("unlink", (), Some(&kwargs)) {
            if !e.is_instance_of::<PyOSError>(py) {
                return Err(e);
            }
            log.call_method1(
                "warning",
                (
                    "звук: временный файл не удалён (%s)",
                    e.value(py).get_type().name()?,
                ),
            )?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn recording_worker_reply<'py>(
    work: &V<'py>,
    disconnected: &V<'py>,
    maximum: usize,
    error: &V<'py>,
) -> PyResult<Option<V<'py>>> {
    if disconnected.call_method0("done")?.is_truthy()? {
        return Ok(None);
    }
    let data = work.call_method0("result")?;
    if data.len()? > maximum {
        return Err(PyErr::from_value(error.call0()?));
    }
    Ok(Some(data))
}

#[pyfunction]
fn recording_playback_block(
    py: Python<'_>,
    path: PathBuf,
    offset: u64,
) -> PyResult<Bound<'_, PyBytes>> {
    let bytes = py.detach(move || -> std::io::Result<Vec<u8>> {
        let mut file = File::open(path)?;
        file.seek(SeekFrom::Start(offset))?;
        read_part(&mut file)
    })?;
    Ok(PyBytes::new(py, &bytes))
}

fn read_part(file: &mut File) -> std::io::Result<Vec<u8>> {
    let mut block = Vec::new();
    file.take(1 << 20).read_to_end(&mut block)?;
    Ok(block)
}

enum Input {
    Pending(PathBuf),
    Active(File),
    Closed,
}

// Один дескриптор для готового временного файла. При отмене save_stream читатель
// может ещё работать в пуле. Закрытие ждёт текущего чтения без GIL и запрещает новые.
#[pyclass(frozen, module = "studio_native._core")]
struct RecordingPlayback(Mutex<Input>);

#[pymethods]
impl RecordingPlayback {
    #[new]
    fn new(path: PathBuf) -> Self {
        Self(Mutex::new(Input::Pending(path)))
    }

    fn read<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        let bytes = py.detach(|| -> std::io::Result<Vec<u8>> {
            let mut input = self
                .0
                .lock()
                .unwrap_or_else(std::sync::PoisonError::into_inner);
            if let Input::Pending(path) = &*input {
                *input = Input::Active(File::open(path)?);
            }
            match &mut *input {
                Input::Active(file) => read_part(file),
                _ => Ok(Vec::new()),
            }
        })?;
        Ok(PyBytes::new(py, &bytes))
    }

    fn close(&self, py: Python<'_>) {
        py.detach(|| {
            *self
                .0
                .lock()
                .unwrap_or_else(std::sync::PoisonError::into_inner) = Input::Closed;
        })
    }
}

#[pyfunction]
fn recording_minutes<'py>(
    text: &str,
    kind: &str,
    mark: &str,
    forms: &D<'py>,
    marks: &D<'py>,
    error: &V<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = forms.py();
    let document = py.import("docx")?.getattr("Document")?;
    let parse = py.import("docx.oxml")?.getattr("parse_xml")?;
    let Some((doc, md)) = minutes_document(text, kind, mark, forms, marks, &document, &parse)?
    else {
        return Err(PyErr::from_value(
            error.call1(("Проверьте текст и форму протокола",))?,
        ));
    };
    let output = py.import("io")?.call_method0("BytesIO")?;
    doc.call_method1("save", (&output,))?;
    let files = PyList::empty(py);
    files.append(("minutes.md", PyBytes::new(py, &md)))?;
    files.append(("minutes.docx", output.call_method0("getvalue")?))?;
    Ok(files)
}

#[pyfunction]
pub(super) fn recording_source<'py>(
    job: &V<'py>,
    path: &V<'py>,
    http: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let listen = job.getattr("listen_media_id")?;
    let id = if listen.is_truthy()? {
        listen
    } else {
        job.getattr("source_media_id")?
    };
    match path.call1((job.getattr("user_id")?, id)) {
        Err(e) if e.is_instance(job.py(), http) => {
            Err(PyErr::from_value(error.call1(("запись удалена",))?))
        }
        other => other,
    }
}

#[pyfunction]
pub(super) fn recording_discard<'py>(
    done: bool,
    copy: &V<'py>,
    files: &V<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let pending = PyList::empty(copy.py());
    if !done {
        if !copy.is_none() {
            pending.append(copy)?;
        }
        pending.call_method1("extend", (files,))?;
    }
    Ok(pending)
}

#[pyfunction]
fn recording_mcp_language<'py>(value: &V<'py>, bad: &V<'py>) -> PyResult<Option<V<'py>>> {
    if !value.is_truthy()? {
        return Ok(None);
    }
    if value.len()? > 200 {
        return Err(PyErr::from_value(
            bad.call1(("слишком длинный код языка распознавания",))?,
        ));
    }
    Ok(Some(value.clone()))
}

#[pyfunction]
pub(super) fn recording_upload_fields<'py>(
    headers: &V<'py>,
    maximum: usize,
    forms: &V<'py>,
    kinds: &V<'py>,
    selection: &V<'py>,
    error: &V<'py>,
) -> PyResult<Upload<'py>> {
    let (name, mime, length, kind) =
        transcript_file_info(headers, maximum, forms.getattr("AUDIO_EXT")?.cast()?)?;
    let Some(mime) = mime else {
        return fail(
            error,
            415,
            "format",
            &forms.getattr("NOT_AUDIO")?.extract::<String>()?,
        );
    };
    if kind.is_truthy()? && (!kinds.contains(&kind)? || selection.is_truthy()?) {
        return fail(error, 422, "minutes", "Проверьте текст и форму протокола");
    }
    Ok((name, mime, length, kind))
}

#[pyfunction]
pub(super) fn recording_upload_plan<'py>(
    uid: i64,
    restricted: &V<'py>,
    headers: &V<'py>,
    engine: Triple<'py>,
    queue: (V<'py>, V<'py>),
    bad: &V<'py>,
    error: &V<'py>,
) -> PyResult<Option<V<'py>>> {
    let py = headers.py();
    let (conn, model, mcp) = engine;
    if dub_locked(restricted, false)? {
        return fail(error, 423, "screen_locked", "студия заперта");
    }
    if queue.0.call1((uid,))?.is_truthy()? {
        return Err(PyErr::from_value(queue.1.call0()?));
    }
    let words = "Проверьте параметры озвучки видео";
    let (mode, mix, volume) = match dub_upload(headers, mcp.is_truthy()?) {
        Ok(None) => return Ok(None),
        Ok(Some(choices)) => choices,
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            return Err(PyErr::from_value(bad.call1((words,))?));
        }
        Err(e) => return Err(e),
    };
    let plan = py.import("video_dub")?.call_method(
        "plan",
        (uid, mode, mix, volume),
        Some(&obj!(py,"submitting"=>true)),
    )?;
    let route = (conn.getattr("id")?, model, conn.getattr("base_url")?);
    if !plan
        .get_item("sources")?
        .get_item("transcribe")?
        .eq(route)?
    {
        return Err(PyErr::from_value(bad.call1((words,))?));
    }
    Ok(Some(plan))
}

#[pyfunction]
fn recording_done<'py>(row: &V<'py>, error: &V<'py>) -> PyResult<V<'py>> {
    if !transcript_ready(row)? {
        return fail(error, 409, "running", "расшифровка ещё не готова");
    }
    Ok(row.clone())
}

#[pyfunction]
pub(super) fn recording_edit<'py>(
    db: &V<'py>,
    uid: i64,
    tid: &V<'py>,
    body: &V<'py>,
    segments: &Bound<'py, PyList>,
) -> PyResult<Bound<'py, PyList>> {
    let py = db.py();
    let app = py.import("transcripts")?;
    let changes = checked(&app, body, segments)?;
    let row = app.call_method1("_done", (uid, tid))?;
    rename(&app, db, &row, tid, body)?;
    let (shown, stored, text) = transcript_patch(
        &row,
        segments,
        &changes,
        app.getattr("MARKER_PREFIX")?.extract()?,
        app.getattr("MARKER_SUFFIX")?.extract()?,
    )?;
    let edits = stored.unwrap_or_else(|| py.None().into_bound(py));
    transcript_apply_edits(db, &edits, &PyString::new(py, &text), tid)?;
    Ok(shown)
}

#[pyfunction]
pub(super) fn recording_remove_source<'py>(
    db: &V<'py>,
    uid: &V<'py>,
    tid: &V<'py>,
    playback: (V<'py>, V<'py>),
    info: &V<'py>,
    actions: Triple<'py>,
    error: &V<'py>,
) -> PyResult<Option<V<'py>>> {
    let (listen, size) = playback;
    let (check, done, media) = actions;
    let actual = info.getattr("st_size")?;
    if actual.le(0)? || !actual.eq(size)? {
        return Err(PyErr::from_value(
            error.call1((404, media.getattr("GONE")?))?,
        ));
    }
    check.call1((uid,))?;
    let source = done.call1((uid, tid))?.get_item("source_media_id")?;
    let remove = transcript_detach(
        db,
        uid,
        tid,
        &source,
        &listen,
        &media.getattr("referenced")?,
    )?;
    Ok(remove.then_some(source))
}

#[pyfunction]
pub(super) fn recording_to_chat(
    row: &V<'_>,
    text: &str,
    maximum: usize,
    error: &V<'_>,
) -> PyResult<(String, String)> {
    if let Some(attachment) = transcript_attachment(row, text, maximum)? {
        return Ok(attachment);
    }
    let digits = maximum.to_string();
    let mut limit = String::new();
    for (n, digit) in digits.chars().enumerate() {
        if n > 0 && (digits.len() - n) % 3 == 0 {
            limit.push(' ');
        }
        limit.push(digit);
    }
    fail(
        error,
        413,
        "too_big",
        &format!("расшифровка длиннее {limit} знаков — в чат её не передать"),
    )
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<RecordingPlayback>()?;
    m.add_function(wrap_pyfunction!(recording_probe, m)?)?;
    m.add_function(wrap_pyfunction!(recording_clean_temp, m)?)?;
    m.add_function(wrap_pyfunction!(recording_clear_worker, m)?)?;
    m.add_function(wrap_pyfunction!(recording_remove_temp, m)?)?;
    m.add_function(wrap_pyfunction!(recording_worker_reply, m)?)?;
    m.add_function(wrap_pyfunction!(recording_playback_block, m)?)?;
    m.add_function(wrap_pyfunction!(recording_minutes, m)?)?;
    m.add_function(wrap_pyfunction!(recording_source, m)?)?;
    m.add_function(wrap_pyfunction!(recording_discard, m)?)?;
    m.add_function(wrap_pyfunction!(recording_mcp_language, m)?)?;
    m.add_function(wrap_pyfunction!(recording_upload_fields, m)?)?;
    m.add_function(wrap_pyfunction!(recording_upload_plan, m)?)?;
    m.add_function(wrap_pyfunction!(recording_done, m)?)?;
    m.add_function(wrap_pyfunction!(recording_edit, m)?)?;
    m.add_function(wrap_pyfunction!(recording_remove_source, m)?)?;
    m.add_function(wrap_pyfunction!(recording_to_chat, m)?)?;
    Ok(())
}
