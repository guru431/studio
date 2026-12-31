//! Проверки перед приёмом файла и выдачей предпросмотра рабочего места.
use crate::agent_files::{project_image_payload, project_pdf_text, project_preview_text};
use crate::project_delivery::{project_upload_options, project_verified_image};
use crate::remote_files::bridge_bytes;
use crate::sqlite::Obj;
use pyo3::exceptions::{PyOSError, PyOverflowError, PySyntaxError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

const IMAGE_SIZE: &str = "Изображение больше 10 МиБ";
const PIXELS: &str = "Изображение больше 16 мегапикселей";

pub(super) fn denied(error: &Obj<'_>, status: u16, code: &str, message: &str) -> PyErr {
    match error.call1((status, code, message)) {
        Ok(e) => PyErr::from_value(e),
        Err(e) => e,
    }
}

fn rejected<T>(result: PyResult<T>, error: &Obj<'_>, limit: &str, odd: &str) -> PyResult<T> {
    result.map_err(|e| {
        if e.is_instance_of::<PyOverflowError>(error.py()) {
            denied(error, 413, "too_large", limit)
        } else if e.is_instance_of::<PyValueError>(error.py()) {
            denied(error, 502, "bridge", odd)
        } else {
            e
        }
    })
}

#[pyfunction]
pub(super) fn workspace_read_text<'py>(
    data: &Obj<'py>,
    limit: usize,
    words: &str,
    error: &Obj<'py>,
    odd: &str,
) -> PyResult<Obj<'py>> {
    rejected(project_preview_text(data, limit, false), error, words, odd)
}

#[pyfunction]
pub(super) fn workspace_raw<'py>(
    data: &Obj<'py>,
    limit: usize,
    words: &str,
    error: &Obj<'py>,
    odd: &str,
) -> PyResult<Obj<'py>> {
    rejected(bridge_bytes(data, limit), error, words, odd)
}

#[pyfunction]
fn workspace_picture<'py>(
    data: &Bound<'py, PyDict>,
    inline: bool,
    limit: usize,
    error: &Obj<'py>,
    odd: &str,
) -> PyResult<Bound<'py, PyDict>> {
    rejected(
        project_image_payload(data, inline, limit),
        error,
        IMAGE_SIZE,
        odd,
    )
}

#[pyfunction]
fn workspace_image<'py>(
    raw: &Obj<'py>,
    maximum: Option<usize>,
    image: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<(Obj<'py>, &'static str)> {
    let py = raw.py();
    let result = project_verified_image(
        raw,
        maximum,
        &image.getattr("open")?,
        &py.import("io")?.getattr("BytesIO")?,
    );
    match result {
        Ok(Some(mime)) => Ok((raw.clone(), mime)),
        Ok(None) => Err(denied(
            error,
            415,
            "not_image",
            "Формат изображения не поддерживается",
        )),
        Err(e) if e.is_instance_of::<PyOverflowError>(py) => {
            let words = if e.value(py).str()?.eq("bytes") {
                IMAGE_SIZE
            } else {
                PIXELS
            };
            Err(denied(error, 413, "too_large", words))
        }
        Err(e)
            if e.is_instance(py, &image.getattr("DecompressionBombError")?)
                || e.is_instance(py, &image.getattr("DecompressionBombWarning")?) =>
        {
            Err(denied(error, 413, "too_large", PIXELS))
        }
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PySyntaxError>(py)
                || e.is_instance_of::<PyValueError>(py) =>
        {
            Err(denied(error, 415, "not_image", "Изображение не читается"))
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub(super) fn workspace_upload<'py>(
    request: &Obj<'py>,
    aid: i64,
    raw: &Obj<'py>,
    capability: &Obj<'py>,
    own: &Obj<'py>,
    error: &Obj<'py>,
    messages: (&str, &str),
) -> PyResult<Bound<'py, PyDict>> {
    let (too_large, invalid) = messages;
    if raw.is_none() {
        return Err(denied(error, 413, "too_large", too_large));
    }
    let headers = request.getattr("headers")?;
    if headers.contains("x-studio-transfer")? {
        capability.call1((aid, "file_upload_parts"))?;
    }
    let options = match project_upload_options(&headers, raw.len()? as u64) {
        Err(e) if e.is_instance_of::<PyValueError>(request.py()) => {
            return Err(denied(error, 422, "invalid", invalid));
        }
        other => other?,
    };
    if options.contains("transfer")?
        && own
            .call1((request, aid))?
            .get_item("user_id")?
            .ne(request.getattr("state")?.getattr("user")?.getattr("id")?)?
    {
        return Err(denied(error, 422, "invalid", invalid));
    }
    Ok(options)
}

#[pyfunction]
pub(super) fn workspace_pdf_mime(header: &str, error: &Obj<'_>, invalid: &str) -> PyResult<bool> {
    match header
        .split(';')
        .next()
        .unwrap_or("")
        .trim()
        .to_ascii_lowercase()
        .as_str()
    {
        "text/plain" => Ok(false),
        "text/markdown" => Ok(true),
        _ => Err(denied(error, 415, "invalid", invalid)),
    }
}

#[pyfunction]
pub(super) fn workspace_pdf_source<'py>(
    raw: Option<&'py [u8]>,
    error: &Obj<'_>,
    too_large: &str,
    invalid: &str,
) -> PyResult<&'py str> {
    let Some(raw) = raw else {
        return Err(denied(error, 413, "too_large", too_large));
    };
    match project_pdf_text(raw) {
        Err(e) if e.value(error.py()).str()?.eq("empty") => {
            Err(denied(error, 422, "empty", "Нет текста для экспорта в PDF"))
        }
        Err(e) if e.is_instance_of::<PyValueError>(error.py()) => {
            Err(denied(error, 422, "invalid", invalid))
        }
        other => other,
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_read_text, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_raw, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_picture, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_image, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_upload, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_pdf_mime, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_pdf_source, m)?)?;
    Ok(())
}
