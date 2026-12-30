//! Передача и редактирование файлов проекта, предпросмотр изображений и рабочий стол Android.
use crate::{
    desktop_view::desktop_start,
    events::{project_path, valid_path},
    remote_files::upload_span,
    schema::{at, is},
    text::trim,
};
use pyo3::exceptions::{PyOverflowError, PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(project_edit, m)?)?;
    m.add_function(wrap_pyfunction!(project_file_operation, m)?)?;
    m.add_function(wrap_pyfunction!(project_upload_name, m)?)?;
    m.add_function(wrap_pyfunction!(project_upload_part, m)?)?;
    m.add_function(wrap_pyfunction!(project_pdf_text, m)?)?;
    m.add_function(wrap_pyfunction!(project_preview_text, m)?)?;
    m.add_function(wrap_pyfunction!(visualization_source, m)?)?;
    m.add_function(wrap_pyfunction!(visualization_directory, m)?)?;
    m.add_function(wrap_pyfunction!(project_image_payload, m)?)?;
    m.add_function(wrap_pyfunction!(project_image_mime, m)?)?;
    m.add_function(wrap_pyfunction!(desktop_operation, m)?)?;
    m.add_function(wrap_pyfunction!(desktop_open, m)?)?;
    Ok(())
}

fn invalid() -> PyErr {
    PyValueError::new_err("invalid")
}
fn invalid_path() -> PyErr {
    PyValueError::new_err("path")
}
fn bad_bridge() -> PyErr {
    PyValueError::new_err("bridge")
}

#[pyfunction]
pub(super) fn project_edit<'py>(
    raw: &Value<'py>,
    path_limit: usize,
    size_limit: usize,
) -> PyResult<Dict<'py>> {
    let py = raw.py();
    let body = match crate::agent_json::json_decode(raw) {
        Ok(v) => v,
        Err(e)
            if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyRecursionError>(py) =>
        {
            return Err(invalid());
        }
        Err(e) => return Err(e),
    };
    let body = body.cast::<PyDict>().map_err(|_| invalid())?;
    let path = body
        .get_item("path")?
        .filter(|v| project_path(v, path_limit))
        .ok_or_else(invalid_path)?;
    let text = body.get_item("text")?.ok_or_else(invalid)?;
    let version = body
        .get_item("version")?
        .filter(|v| v.is_instance_of::<PyString>())
        .ok_or_else(invalid)?;
    if text.extract::<&str>().map_err(|_| invalid())?.len() > size_limit {
        return Err(PyOverflowError::new_err("size"));
    }
    Ok(obj!(py,"path"=>path,"text"=>text,"version"=>version))
}

#[pyfunction]
pub(super) fn project_file_operation<'py>(
    op: &str,
    path: &Value<'py>,
    destination: &Value<'py>,
    maximum: usize,
) -> PyResult<Dict<'py>> {
    if !project_path(path, maximum) || !destination.is_none() && !project_path(destination, maximum)
    {
        return Err(invalid_path());
    }
    if !path.is_truthy()? || (op == "move") == destination.is_none() || destination.eq("")? {
        return Err(invalid());
    }
    Ok(obj!(path.py(),"operation"=>op,"path"=>path,"destination"=>destination))
}

#[pyfunction]
pub(super) fn project_upload_name(header: &str, maximum: usize) -> PyResult<String> {
    let mut raw = header.as_bytes();
    let mut decoded = Vec::with_capacity(raw.len());
    while !raw.is_empty() {
        if raw[0] == b'%' && raw.len() >= 3 {
            if let (Some(a), Some(b)) =
                ((raw[1] as char).to_digit(16), (raw[2] as char).to_digit(16))
            {
                decoded.push((a * 16 + b) as u8);
                raw = &raw[3..];
                continue;
            }
        }
        decoded.push(raw[0]);
        raw = &raw[1..];
    }
    let path = String::from_utf8(decoded).map_err(|_| invalid_path())?;
    if path.is_empty() || !valid_path(&path, maximum) {
        return Err(invalid_path());
    }
    Ok(path)
}

#[pyfunction]
pub(super) fn project_upload_part<'py>(
    py: Python<'py>,
    token: &str,
    content_range: &str,
    length: u64,
    replace: &Value<'py>,
) -> PyResult<(Dict<'py>, Option<u8>)> {
    let (offset, total) = upload_span(token, content_range, length).ok_or_else(invalid)?;
    if replace.is_truthy()? {
        return Err(invalid());
    }
    Ok((
        obj!(py,"transfer"=>token,"offset"=>offset,"total"=>total),
        (offset + length == total).then_some(60),
    ))
}

#[pyfunction]
pub(super) fn project_pdf_text(raw: &[u8]) -> PyResult<&str> {
    let text = std::str::from_utf8(raw.strip_prefix(b"\xef\xbb\xbf").unwrap_or(raw))
        .map_err(|_| invalid())?;
    if trim(text).is_empty() {
        return Err(PyValueError::new_err("empty"));
    }
    Ok(text)
}

#[pyfunction]
pub(super) fn project_preview_text<'py>(
    data: &Value<'py>,
    maximum: usize,
    skill: bool,
) -> PyResult<Value<'py>> {
    let text = at(data, &["text"])
        .filter(|v| v.is_instance_of::<PyString>())
        .ok_or_else(bad_bridge)?;
    let size = match text.extract::<&str>() {
        Ok(s) => s.len(),
        Err(_) if skill => text
            .call_method1("encode", ("utf-8", "surrogatepass"))?
            .len()?,
        Err(_) => return Err(bad_bridge()),
    };
    if size > maximum {
        return Err(if skill {
            bad_bridge()
        } else {
            PyOverflowError::new_err("size")
        });
    }
    Ok(text)
}

#[pyfunction]
pub(super) fn visualization_source(source: &str, suffixes: Vec<String>) -> (bool, bool) {
    let lower = source.to_lowercase();
    let absolute = matches!(source.as_bytes(),[b'/'|b'\\',..]|[b'A'..=b'Z'|b'a'..=b'z',b':',..]);
    (suffixes.iter().any(|s| lower.ends_with(s)), absolute)
}

#[pyfunction]
pub(super) fn visualization_directory<'py>(
    projects: &Value<'py>,
    pid: &str,
) -> PyResult<Value<'py>> {
    if let Some(items) = at(projects, &["items"]) {
        for row in items.try_iter()? {
            let row = row?;
            if is(&row, &["pid"], pid) {
                if let Some(dir) = at(&row, &["dir"]).filter(|v| v.is_instance_of::<PyString>()) {
                    return Ok(dir);
                }
            }
        }
    }
    Ok(PyString::new(projects.py(), "").into_any())
}

#[pyfunction]
pub(super) fn project_image_payload<'py>(
    data: &Dict<'py>,
    inline: bool,
    maximum: usize,
) -> PyResult<Dict<'py>> {
    let image = if inline {
        data.get_item("image")?
            .and_then(|v| v.cast_into::<PyDict>().ok())
            .ok_or_else(bad_bridge)?
    } else {
        data.clone()
    };
    if let Some(text) = image
        .get_item("data")?
        .filter(|v| v.is_instance_of::<PyString>())
    {
        if text.len()? > maximum.div_ceil(3).saturating_mul(4) {
            return Err(PyOverflowError::new_err("size"));
        }
    }
    Ok(image)
}

#[pyfunction]
pub(super) fn project_image_mime(
    kind: &Value<'_>,
    width: u64,
    height: u64,
) -> PyResult<&'static str> {
    let mime = match kind.extract::<&str>() {
        Ok("PNG") => "image/png",
        Ok("JPEG") => "image/jpeg",
        Ok("WEBP") => "image/webp",
        Ok("GIF") => "image/gif",
        _ => return Err(PyValueError::new_err("format")),
    };
    if width.saturating_mul(height) > 16_000_000 {
        return Err(PyOverflowError::new_err("pixels"));
    }
    Ok(mime)
}

#[pyfunction]
pub(super) fn desktop_operation(op: &str, values: &Dict<'_>, android: bool) -> PyResult<String> {
    if android
        && (op == "clipboard"
            || values
                .get_item("monitor")?
                .is_some_and(|v| !v.eq(0).unwrap_or(false)))
    {
        return Err(PyValueError::new_err("android"));
    }
    Ok(format!("desktop_{op}"))
}

#[pyfunction]
pub(super) fn desktop_open<'py>(data: &Dict<'py>, android: bool) -> PyResult<(Dict<'py>, u16)> {
    let yes = PyBool::new(data.py(), true);
    if android && data.get_item("waiting")?.is_some_and(|v| v.is(yes)) {
        return Ok((obj!(data.py(),"waiting"=>true), 202));
    }
    let result = desktop_start(data)?;
    if android {
        if let Some(touch) = data.get_item("touch")? {
            result.set_item("touch", touch.is(yes))?;
        }
    }
    Ok((result, 200))
}
