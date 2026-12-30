//! Подготовка источников для MCP. Доступ проверяется до чтения файлов истории.
use crate::async_task::{Io, Task, Value};
use crate::mcp_pipeline::mcp_clone_supported;
use crate::mcp_section_media::{mcp_mask_source, mcp_upload_source, mcp_voice_parameters};
use crate::mcp_store::{mcp_active_records, mcp_recover_records};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

async fn stored(io: &Io, uid: &Value, file: &Value, original: bool) -> PyResult<Value> {
    io.wait(|py| {
        let forms = py.import("forms")?;
        let id = file.getattr(py, "media_id")?;
        if original {
            forms.call_method1("history_file", (uid, id))
        } else {
            forms.call_method1("photo", (uid, py.None(), id))
        }
    })
    .await
}

fn validated(py: Python<'_>, result: PyResult<Value>) -> PyResult<Value> {
    match result {
        Err(e) if e.matches(py, &py.import("forms")?.getattr("UploadError")?)? => {
            let error = e.value(py);
            let args = (error.str()?, "invalid", error.getattr("status")?);
            Err(PyErr::from_value(
                py.import("mcp_client")?.call_method1("refused", args)?,
            ))
        }
        other => other,
    }
}

#[pyfunction]
fn mcp_prepare_media(
    session: Value,
    kind: String,
    file: Value,
    named: bool,
    original: bool,
) -> Task {
    Task::new(move |io| async move {
        let (data, mime, name, normalize) = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let helpers = (
                app.getattr("mcp")?,
                app.getattr("protected_policy")?,
                app.getattr("forms")?.getattr("audio_type")?,
                app.getattr("INLINE_MIME")?,
            );
            let max = app.getattr("UPLOAD_MAX")?.extract()?;
            let (data, mime, name, normalize) = mcp_upload_source(
                session.bind(py),
                &kind,
                file.bind(py),
                (named, original),
                max,
                helpers,
            )?;
            Ok::<_, PyErr>((
                data.map(|bin| bin.into_any().unbind()),
                mime.unbind(),
                name.map(Bound::unbind),
                normalize,
            ))
        })?;
        let prepared = async {
            let raw = if let Some(value) = data {
                value
            } else {
                let uid = Python::attach(|py| session.getattr(py, "uid"))?;
                stored(&io, &uid, &file, original).await?
            };
            if !normalize {
                return Ok(raw);
            }
            io.wait(|py| {
                let forms = py.import("forms")?;
                let pixels = forms.getattr(if original {
                    "HISTORY_PIXELS"
                } else {
                    "MAX_PIXELS"
                })?;
                let args = (forms.getattr("normalize_image")?, raw, pixels);
                py.import("asyncio")?.call_method(
                    "to_thread",
                    args,
                    Some(&obj!(py,"fit"=>!original)),
                )
            })
            .await
        }
        .await;
        Python::attach(|py| {
            let data = validated(py, prepared)?;
            if original
                && data.bind(py).len()?
                    > py.import("forms")?
                        .getattr("MAX_UPLOAD")?
                        .extract::<usize>()?
            {
                return Err(PyErr::from_value(py.import("mcp_client")?.call_method1(
                    "refused",
                    ("После подготовки фото больше 10 МиБ", "too_big", 413),
                )?));
            }
            (data, mime, name).into_py_any(py)
        })
    })
}

#[pyfunction]
fn mcp_prepare_mask(uid: Value, file: Value, image: Value, item: Value) -> Task {
    Task::new(move |io| async move {
        let inline = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let policy = app.getattr("protected_policy")?;
            let refused = app.getattr("mcp")?.getattr("refused")?;
            let limit = app.getattr("UPLOAD_MAX")?.extract()?;
            let data = mcp_mask_source(
                uid.bind(py),
                file.bind(py),
                item.bind(py),
                &policy,
                &refused,
                limit,
            )?;
            Ok::<_, PyErr>(data.map(|bin| bin.into_any().unbind()))
        })?;
        let converted = async {
            let raw = match inline {
                Some(raw) => raw,
                None => stored(&io, &uid, &file, true).await?,
            };
            io.wait(|py| {
                let prepare = py.import("images")?.getattr("prepare_brush_mask")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (prepare, raw, image))
            })
            .await
        }
        .await;
        Python::attach(|py| validated(py, converted))
    })
}

#[pyfunction]
fn mcp_reference_voice(
    session: Value,
    section: String,
    tool: Py<PyDict>,
    voice: Value,
    files: Py<PyDict>,
    args: Py<PyDict>,
    transfer: Value,
) -> Task {
    Task::new(move |io| async move {
        let sample = io
            .wait(|py| {
                if !mcp_clone_supported(&section, tool.bind(py), files.bind(py))? {
                    let args = ("Инструмент MCP не принимает образец голоса", "invalid", 422);
                    return Err(PyErr::from_value(
                        py.import("mcp_client")?.call_method1("refused", args)?,
                    ));
                }
                py.import("voices")?
                    .call_method1("reference", (session.getattr(py, "uid")?, voice))
            })
            .await?;
        let (values, audio) = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let (audio, text) = sample.bind(py).extract()?;
            let max = app.getattr("UPLOAD_MAX")?.extract()?;
            let refused = app.getattr("mcp")?.getattr("refused")?;
            let values = mcp_voice_parameters(
                tool.bind(py),
                args.bind(py),
                &audio,
                &text,
                max,
                &app.getattr("check_bounds")?,
                &refused,
            )?;
            Ok::<_, PyErr>((values.unbind(), audio.unbind()))
        })?;
        let result = io
            .wait(|py| {
                let options = obj!(py, "transfer"=>transfer);
                py.import("mcp_sections")?.call_method(
                    "upload_artifact",
                    (session, audio, "audio/wav"),
                    Some(&options),
                )
            })
            .await?;
        Python::attach(|py| {
            values
                .bind(py)
                .set_item("reference_artifact_id", result.bind(py).get_item("id")?)?;
            Ok(values.into_any())
        })
    })
}

#[pyfunction]
fn mcp_watch_queue() -> Task {
    Task::new(|io| async move {
        Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let db = app.getattr("state")?.getattr("DB")?;
            mcp_recover_records(
                &db,
                &app.getattr("SPEECH_QUEUE")?,
                &app.getattr("end_history")?,
            )
        })?;
        let mut cursor: Option<(Value, Value)> = None;
        loop {
            let (batch, next) = Python::attach(|py| {
                let app = py.import("mcp_sections")?;
                let start = match cursor.take() {
                    Some((created, id)) => (created.into_bound(py), id.into_bound(py)),
                    None => (0.0.into_bound_py_any(py)?, "".into_bound_py_any(py)?),
                };
                let db = app.getattr("state")?.getattr("DB")?;
                let limit = app.getattr("HISTORY_BATCH")?.extract()?;
                let (rows, next) = mcp_active_records(&db, start, limit)?;
                let pending = (!rows.is_empty()).then(|| rows.unbind());
                Ok::<_, PyErr>((
                    pending,
                    next.map(|(created, id)| (created.unbind(), id.unbind())),
                ))
            })?;
            cursor = next;
            if let Some(rows) = batch {
                io.wait(|py| {
                    let app = py.import("mcp_sections")?;
                    let tasks = rows
                        .bind(py)
                        .iter()
                        .map(|row| app.call_method1("refresh_history", (row,)))
                        .collect::<PyResult<Vec<_>>>()?;
                    let options = obj!(py,"return_exceptions"=>true);
                    app.getattr("asyncio")?.call_method(
                        "gather",
                        PyTuple::new(py, tasks)?,
                        Some(&options),
                    )
                })
                .await?;
            }
            if cursor.is_none() {
                io.wait(|py| py.import("asyncio")?.call_method1("sleep", (4,)))
                    .await?;
            }
        }
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_prepare_media, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_prepare_mask, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_reference_voice, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_watch_queue, m)?)?;
    Ok(())
}
