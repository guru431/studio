//! Формы медиа. Разбор всех полей происходит до передачи результата обработчику.
use crate::{
    async_task::{Task, Value},
    sqlite::Obj,
    translation_intake::fail,
    uploads::{audio_fields, document_fields, image_fields},
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyFileNotFoundError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyList, PyTuple};

#[pyfunction]
fn form_read_body(request: Value, limit: usize) -> Task {
    Task::new(move |io| async move {
        let body = io
            .wait(|py| {
                py.import("auth")?
                    .call_method1("small_body", (request, limit))
            })
            .await?;
        Python::attach(|py| {
            if body.is_none(py) {
                return fail(
                    &py.import("forms")?.getattr("HTTPException")?,
                    413,
                    "too_big",
                    "слишком большое тело запроса",
                );
            }
            Ok(body)
        })
    })
}

#[pyfunction]
fn form_history_picture(user_id: i64, media_id: Value, limit: usize) -> Task {
    Task::new(move |io| async move {
        let path = Python::attach(|py| {
            let media = py.import("media")?;
            if !crate::device_catalog::hex_id(media_id.bind(py), 32) {
                let error = py.import("forms")?.getattr("HTTPException")?;
                return Err(PyErr::from_value(
                    error.call1((404, media.getattr("GONE")?))?,
                ));
            }
            media
                .call_method1("path", (user_id, media_id))
                .map(Bound::unbind)
        })?;
        let loaded = io
            .wait(|py| {
                let app = py.import("forms")?;
                app.getattr("asyncio")?
                    .call_method1("to_thread", (app.getattr("_load")?, path, limit))
            })
            .await;
        Python::attach(|py| match loaded {
            Err(error) if error.is_instance_of::<PyOSError>(py) => {
                let app = py.import("forms")?;
                let (status, detail) = if error.is_instance_of::<PyFileNotFoundError>(py) {
                    (404, app.getattr("media")?.getattr("GONE")?)
                } else {
                    (503, app.getattr("STORAGE")?)
                };
                Err(PyErr::from_value(
                    app.call_method1("HTTPException", (status, detail))?,
                ))
            }
            other => other,
        })
    })
}

#[pyfunction]
fn form_photo_input(user_id: i64, upload: Value, source_id: Value, max_pixels: usize) -> Task {
    Task::new(move |io| async move {
        let upload = if Python::attach(|py| upload.is_none(py)) {
            if Python::attach(|py| source_id.is_none(py)) {
                return Ok(upload);
            }
            // Картинка из ленты может превышать предел для фото с устройства.
            let source = io
                .wait(|py| {
                    let app = py.import("forms")?;
                    app.call_method1(
                        "history_file",
                        (user_id, source_id, app.getattr("HISTORY_MAX")?),
                    )
                })
                .await?;
            io.wait(|py| {
                let app = py.import("forms")?;
                app.getattr("asyncio")?.call_method1(
                    "to_thread",
                    (app.getattr("_fit_history")?, source, max_pixels),
                )
            })
            .await?
        } else {
            upload
        };
        io.wait(|py| {
            let app = py.import("forms")?;
            app.getattr("asyncio")?.call_method1(
                "to_thread",
                (app.getattr("normalize_image")?, upload, max_pixels),
            )
        })
        .await
    })
}

fn fields<'py, T>(
    raw: &Obj<'py>,
    content_type: &Obj<'py>,
    expected: &str,
    error: Obj<'py>,
    decode: impl FnOnce(usize, Obj<'py>) -> PyResult<T>,
) -> PyResult<T> {
    let py = raw.py();
    let (count, parts) = py
        .import("upload_parts")?
        .call_method1("parse", (raw, content_type, expected, &error))?
        .extract()?;
    match decode(count, parts) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            let args = e.value(py).getattr("args")?.cast_into::<PyTuple>()?;
            Err(PyErr::from_value(error.call1(args)?))
        }
        other => other,
    }
}

#[pyfunction]
fn form_document_parts<'py>(
    raw: &Obj<'py>,
    content_type: &Obj<'py>,
    max_files: usize,
) -> PyResult<Bound<'py, PyList>> {
    let app = raw.py().import("documents")?;
    fields(
        raw,
        content_type,
        "файлом в поле file",
        app.getattr("DocumentError")?,
        |count, parts| {
            document_fields(
                &parts,
                count,
                max_files,
                app.getattr("DOC_MAX")?.extract()?,
                &app.getattr("clean_name")?,
            )
        },
    )
}

#[pyfunction]
#[pyo3(signature=(raw, content_type, *, max_bytes))]
fn form_audio_parts<'py>(
    raw: &Obj<'py>,
    content_type: &Obj<'py>,
    max_bytes: usize,
) -> PyResult<Obj<'py>> {
    let py = raw.py();
    let app = py.import("forms")?;
    fields(
        raw,
        content_type,
        "записью audio",
        app.getattr("UploadError")?,
        |_, parts| {
            audio_fields(
                &parts,
                max_bytes,
                app.getattr("FIELD_MAX")?.extract()?,
                app.getattr("AUDIO_EXT")?.cast()?,
                app.getattr("NOT_AUDIO")?.extract()?,
            )?
            .into_bound_py_any(py)
        },
    )
}

#[pyfunction]
fn form_image_parts<'py>(
    raw: &Obj<'py>,
    content_type: &Obj<'py>,
    extra_files: &Obj<'py>,
    file_fields: &Obj<'py>,
    max_upload: usize,
) -> PyResult<Obj<'py>> {
    let py = raw.py();
    let app = py.import("image_upload")?;
    let expected = format!("файлом {}", file_fields.get_item(0)?);
    fields(
        raw,
        content_type,
        &expected,
        app.getattr("UploadError")?,
        |_, parts| {
            image_fields(
                &parts,
                extra_files,
                file_fields.extract()?,
                max_upload,
                app.getattr("MAX_UPLOAD")?.extract()?,
            )?
            .into_bound_py_any(py)
        },
    )
}

#[pyfunction]
fn document_plain<'py>(data: &Bound<'py, PyBytes>) -> PyResult<Obj<'py>> {
    let py = data.py();
    let app = py.import("documents")?;
    match crate::documents::plain_text(data, app.getattr("UTF16_ZEROS")?.extract()?) {
        Err(error) if error.is_instance_of::<PyValueError>(py) => Err(PyErr::from_value(
            app.call_method1("DocumentError", (app.getattr("UNREADABLE_TEXT")?,))?,
        )),
        result => result.map(Bound::into_any),
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(form_read_body, m)?)?;
    m.add_function(wrap_pyfunction!(form_history_picture, m)?)?;
    m.add_function(wrap_pyfunction!(form_photo_input, m)?)?;
    m.add_function(wrap_pyfunction!(form_document_parts, m)?)?;
    m.add_function(wrap_pyfunction!(form_audio_parts, m)?)?;
    m.add_function(wrap_pyfunction!(form_image_parts, m)?)?;
    m.add_function(wrap_pyfunction!(document_plain, m)?)
}
