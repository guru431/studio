//! После фиксации удаления отдельно сверяем ссылки перед удалением каждого файла.
use super::prefix;
use crate::{
    async_task::{Io, Task, Value},
    audio_history::{speech_purge, transcript_purge},
    scan_requests::scan_discard_files,
    sqlite::write_nested,
    translation_history::translation_purge,
};
use pyo3::prelude::*;

pub(super) async fn discard(
    io: &Io,
    uid: i64,
    files: Vec<Value>,
    section: &str,
    action: &str,
) -> PyResult<()> {
    for file in files {
        let linked = Python::attach(|py| {
            py.import("media")?
                .call_method1("referenced", (uid, &file))?
                .is_truthy()
        })?;
        if !linked {
            io.wait(|py| py.import(section)?.call_method1(action, (uid, file)))
                .await?;
        }
    }
    Ok(())
}

#[pyfunction]
fn document_purge_record(uid: i64, id: Value, transcript: bool) -> Task {
    Task::new(move |io| async move {
        let files = Python::attach(|py| -> PyResult<_> {
            let db = py.import("state")?.getattr("DB")?;
            let owner = uid.into_pyobject(py)?.into_any();
            let files = if transcript {
                write_nested(&db, || transcript_purge(&db, &owner, id.bind(py)))?
            } else {
                scan_discard_files(&db, &owner, id.bind(py))?
            };
            Ok(files.map(|files| files.iter().map(Bound::unbind).collect::<Vec<_>>()))
        })?;
        let Some(files) = files else {
            return Ok(Python::attach(|py| py.None()));
        };
        discard(&io, uid, files, "media", "delete_async").await?;
        Python::attach(|py| {
            let (app, message) = if transcript {
                ("transcripts", "расшифровка %s: удалена")
            } else {
                ("ocr", "ocr %s: удалён")
            };
            py.import(app)?
                .getattr("log")?
                .call_method1("info", (message, prefix(id.bind(py))?))?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn speech_purge_record(uid: i64, id: Value) -> Task {
    Task::new(move |io| async move {
        let file = Python::attach(|py| -> PyResult<_> {
            let db = py.import("state")?.getattr("DB")?;
            let owner = uid.into_pyobject(py)?.into_any();
            let row = write_nested(&db, || speech_purge(&db, &owner, id.bind(py)))?;
            if row.is_none() {
                return Ok(None);
            }
            Ok(Some(row.get_item("media_id")?.unbind()))
        })?;
        if let Some(file) = file {
            io.wait(|py| py.import("speeches")?.call_method1("_drop", (uid, file)))
                .await?;
            Python::attach(|py| {
                py.import("speeches")?
                    .getattr("log")?
                    .call_method1("info", ("озвучка %s: удалена", prefix(id.bind(py))?))
                    .map(drop)
            })?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn translation_purge_record(uid: i64, id: Value, expires: Value) -> Task {
    Task::new(move |io| async move {
        let result = Python::attach(|py| {
            let db = py.import("state")?.getattr("DB")?;
            let terminal = py.import("ocr")?.getattr("TERMINAL")?;
            let error = py.import("translate")?.getattr("HTTPException")?;
            write_nested(&db, || {
                translation_purge(&db, uid, id.bind(py), expires.bind(py), &terminal, &error)
            })
            .map(|pair| pair.map(|(scan, media)| (scan.map(Bound::unbind), media.unbind())))
        })?;
        let Some((scan, file)) = result else {
            return Ok(Python::attach(|py| py.None()));
        };
        if let Some(scan) = scan {
            io.wait(|py| py.import("ocr")?.call_method1("remove", (uid, scan)))
                .await?;
        }
        if !Python::attach(|py| file.is_none(py)) {
            discard(&io, uid, vec![file], "media", "delete_async").await?;
        }
        Python::attach(|py| {
            py.import("translate")?
                .getattr("log")?
                .call_method1("info", ("перевод %s: удалён", prefix(id.bind(py))?))?;
            Ok(py.None())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(document_purge_record, m)?)?;
    m.add_function(wrap_pyfunction!(speech_purge_record, m)?)?;
    m.add_function(wrap_pyfunction!(translation_purge_record, m)?)
}
