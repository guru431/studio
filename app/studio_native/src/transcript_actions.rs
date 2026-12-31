//! Ленты аудио и правки расшифровки. Между чтением файла и записью заново проверяем владельца.
use crate::{
    agent_json::json_decode,
    audio_execution::transcript_next_text,
    audio_history::{transcript_backfill, transcript_playback},
    audio_updates::{transcript_discard_edits, transcript_rename, transcript_restore_text},
    speech::edited_segments,
    sqlite::Obj,
    transcript::{check_edits, transcript_text},
    transcript_history::transcript_edits,
};
use pyo3::exceptions::{PyFileNotFoundError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

/// При восстановлении индекса не удерживаем курсор на время чтения файла.
/// Сама выборка не загружает в память историю правок до возврата из потока.
#[pyclass(module = "studio_native._core")]
#[derive(Default)]
pub(super) struct TranscriptIndex {
    last: String,
    #[pyo3(get)]
    pub(super) filled: usize,
}

#[pymethods]
impl TranscriptIndex {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    pub(super) fn next_file<'py>(&mut self, db: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
        let py = db.py();
        let app = py.import("transcripts")?;
        let media = app.getattr("media")?;
        let http = app.getattr("HTTPException")?;
        loop {
            let last = self.last.as_str().into_pyobject(py)?.into_any();
            let Some((id, uid, mid)) =
                transcript_next_text(db, "id, user_id, result_media_id", last)?
            else {
                return Ok(None);
            };
            self.last = id.extract()?;
            match media.call_method1("path", (uid, mid)) {
                Err(e)
                    if e.is_instance(py, &http)
                        || e.is_instance_of::<PyFileNotFoundError>(py)
                        || e.is_instance_of::<PyValueError>(py) =>
                {
                    continue;
                }
                other => return other.map(Some),
            }
        }
    }

    #[staticmethod]
    fn read<'py>(path: &Obj<'py>) -> PyResult<Obj<'py>> {
        json_decode(&path.call_method0("read_bytes")?)
    }

    pub(super) fn save(&mut self, db: &Obj<'_>, result: &Obj<'_>) -> PyResult<()> {
        let py = db.py();
        let id = self.last.as_str().into_pyobject(py)?;
        self.filled += transcript_backfill(
            db,
            &id,
            result,
            &py.import("transcripts")?.getattr("text_of")?,
        )?;
        Ok(())
    }
}

#[pyfunction]
fn audio_history_page<'py>(
    db: &Obj<'py>,
    uid: i64,
    cursor: (Obj<'py>, Obj<'py>, Obj<'py>),
    recording: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let py = db.py();
    let table = if recording { "transcripts" } else { "speeches" };
    let app = py.import(table)?;
    let columns = if recording {
        app.getattr("COLUMNS")?.extract::<String>()?
    } else {
        "*".into()
    };
    let (stamp, id, limit) = cursor;
    let rows = py.import("db")?.call_method1(
        "page",
        (
            db,
            table,
            uid,
            stamp,
            id,
            limit,
            columns,
            " AND deleted IS NULL",
        ),
    )?;
    let items = if recording {
        let render = app.getattr("_out")?;
        let items = PyList::empty(py);
        for row in rows.try_iter()? {
            items.append(render.call1((row?,))?)?;
        }
        items.into_any()
    } else {
        app.call_method1("_batch", (rows,))?
    };
    Ok(obj!(py, "items"=>items))
}

fn input<T>(app: &Obj<'_>, value: PyResult<T>) -> PyResult<T> {
    let py = app.py();
    match value {
        Err(e) if e.is_instance_of::<PyValueError>(py) => Err(PyErr::from_value(
            app.call_method1("_bad", (e.value(py).str()?,))?,
        )),
        other => other,
    }
}

pub(super) fn checked<'py>(
    app: &Obj<'py>,
    body: &Obj<'py>,
    segments: &Bound<'py, PyList>,
) -> PyResult<Bound<'py, PyDict>> {
    input(
        app,
        check_edits(
            segments,
            body.getattr("texts")?.cast()?,
            body.getattr("names")?.cast()?,
            body.getattr("speakers")?.cast()?,
            app.getattr("EDIT_TEXT_MAX")?.extract()?,
            app.getattr("NAME_EDIT_MAX")?.extract()?,
        ),
    )
}

pub(super) fn rename(
    app: &Obj<'_>,
    db: &Obj<'_>,
    row: &Obj<'_>,
    id: &Obj<'_>,
    body: &Obj<'_>,
) -> PyResult<()> {
    let raw = body.getattr("name")?;
    if raw.is_none() {
        return Ok(());
    }
    let name = input(
        app,
        app.getattr("documents")?.call_method1(
            "rename",
            (raw, row.get_item("name")?, app.getattr("NAME_MAX")?),
        ),
    )?;
    transcript_rename(db, &name, id)?;
    let code: String = id.extract::<&str>()?.chars().take(8).collect();
    app.getattr("log")?
        .call_method1("info", ("расшифровка %s: переименована", code))?;
    Ok(())
}

#[pyfunction]
pub(super) fn transcript_edit_request<'py>(
    db: &Obj<'py>,
    uid: i64,
    id: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<(Obj<'py>, bool)> {
    let app = db.py().import("transcripts")?;
    for key in ["texts", "names", "speakers"] {
        if body.getattr(key)?.is_truthy()? {
            return Ok((app.call_method1("_done", (uid, id))?, true));
        }
    }
    // Одно переименование допускается и для идущего задания.
    if !body.getattr("name")?.is_none() {
        rename(&app, db, &app.call_method1("_row", (uid, id))?, id, body)?;
    }
    Ok((app.call_method1("_row", (uid, id))?, false))
}

#[pyfunction]
pub(super) fn transcript_reset<'py>(
    db: &Obj<'py>,
    uid: i64,
    id: &Obj<'py>,
    result: Option<&Obj<'py>>,
) -> PyResult<Obj<'py>> {
    let py = db.py();
    let app = py.import("transcripts")?;
    app.call_method1("_row", (uid, id))?;
    let original = if let Some(result) = result {
        let rows = edited_segments(
            py,
            result.get_item("segments")?.cast()?,
            &transcript_edits(&py.None().into_bound(py))?,
            app.getattr("MARKER_PREFIX")?.extract()?,
            app.getattr("MARKER_SUFFIX")?.extract()?,
        )?;
        let text = transcript_text(&rows)?.into_pyobject(py)?;
        transcript_restore_text(db, &text, id)?;
        let prefix: String = id.extract::<&str>()?.chars().take(8).collect();
        app.getattr("log")?
            .call_method1("info", ("расшифровка %s: правки сброшены", prefix))?;
        Some(rows)
    } else {
        transcript_discard_edits(db, id)?;
        None
    };
    app.call_method1("_out", (app.call_method1("_row", (uid, id))?, original))
}

type Playback<'py> = ((Obj<'py>, Obj<'py>), Obj<'py>);

#[pyfunction]
pub(super) fn transcript_copy_path<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    id: &Obj<'py>,
) -> PyResult<Playback<'py>> {
    let app = db.py().import("transcripts")?;
    let media = app.getattr("media")?;
    let row = app.call_method1("_done", (uid, id))?;
    let Some(playback) = transcript_playback(db, uid, &row)? else {
        return Err(PyErr::from_value(
            app.call_method1("HTTPException", (404, media.getattr("GONE")?))?,
        ));
    };
    let path = media.call_method1("path", (uid, &playback.0))?;
    Ok((playback, path))
}

#[pyfunction]
fn transcript_copy_info<'py>(path: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = path.py();
    match path.call_method0("stat") {
        Err(e) if e.is_instance_of::<PyOSError>(py) => {
            let app = py.import("transcripts")?;
            let (status, detail) = if e.is_instance_of::<PyFileNotFoundError>(py) {
                (404, app.getattr("media")?.getattr("GONE")?)
            } else {
                let message = app.getattr("forms")?.getattr("STORAGE")?;
                (
                    503,
                    obj!(py, "code"=>"storage", "message"=>message).into_any(),
                )
            };
            Err(PyErr::from_value(
                app.call_method1("HTTPException", (status, detail))?,
            ))
        }
        other => other,
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<TranscriptIndex>()?;
    m.add_function(wrap_pyfunction!(audio_history_page, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_edit_request, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_reset, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_copy_path, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_copy_info, m)?)?;
    Ok(())
}
