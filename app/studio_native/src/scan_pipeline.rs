//! Операции над страницами, доступ к исходному файлу и вызов модели остаются в Python.
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn document_stage(stage: &str, elapsed: f64) -> String {
    if stage != "жду карту" {
        return stage.to_owned();
    }
    let seconds = elapsed as u64;
    format!("{stage} · {}:{:02}", seconds / 60, seconds % 60)
}

#[pyfunction]
pub(super) fn photo_reader<'py>(links: &Value<'py>, reader: &Value<'py>) -> PyResult<Value<'py>> {
    if reader.is_none() || !reader.get_item(0)?.getattr("s06")?.is_truthy()? {
        return Ok(reader.clone());
    }
    let mut fallback = None;
    for link in links.try_iter()? {
        let link = link?;
        let conn = link.getattr("connection")?;
        if conn.getattr("s06")?.is_truthy()? {
            continue;
        }
        let models = link.getattr("models")?;
        if models.is_truthy()? {
            let proxied = conn.getattr("proxied")?.is_truthy()?;
            if proxied || fallback.is_none() {
                fallback = Some(
                    (conn, models.get_item(0)?)
                        .into_pyobject(links.py())?
                        .into_any(),
                );
            }
            if proxied {
                break;
            }
        }
    }
    fallback.ok_or_else(|| PyValueError::new_err(()))
}

#[pyfunction]
pub(super) fn scan_tiff<'py>(
    image: &Value<'py>,
    pages: &Value<'py>,
    name: &str,
    limits: (u64, usize, usize),
    transpose: &Value<'py>,
    png: &Value<'py>,
) -> PyResult<Value<'py>> {
    let (pixels, side, maximum) = limits;
    let py = image.py();
    let converted = PyList::empty(py);
    let mut size = 0usize;
    for n in pages.try_iter()? {
        let n = n?.extract::<i64>()?;
        image.call_method1("seek", (n - 1,))?;
        let w = image.getattr("width")?.extract::<u64>()?;
        let h = image.getattr("height")?.extract::<u64>()?;
        if w.saturating_mul(h) > pixels {
            return Ok(PyString::new(py, "pixels").into_any());
        }
        let frame = transpose
            .call1((image,))?
            .call_method1("convert", ("RGB",))?;
        frame.call_method1("thumbnail", ((side, side),))?;
        let raw = png.call1((frame,))?;
        size = size.saturating_add(raw.len()?);
        if size > maximum {
            return Ok(PyString::new(py, "size").into_any());
        }
        converted.append((format!("{name}.{n}.png"), raw))?;
    }
    Ok(converted.into_any())
}

#[pyfunction]
pub(super) fn scan_uploads<'py>(
    files: &List<'py>,
    formats: &List<'py>,
    mime: &Bound<'py, PyDict>,
) -> PyResult<List<'py>> {
    let out = PyList::empty(files.py());
    if formats.is_empty() {
        let file = files.get_item(0)?;
        out.append((file.get_item(0)?, file.get_item(1)?, "application/pdf"))?;
    } else {
        for (file, fmt) in files.iter().zip(formats.iter()) {
            out.append((
                file.get_item(0)?,
                file.get_item(1)?,
                mime.as_any().get_item(fmt)?,
            ))?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn scan_edited(text: &str, maximum: usize) -> PyResult<&str> {
    let s = trim(text);
    if s.is_empty() {
        return Err(PyValueError::new_err("текст страницы пуст"));
    }
    if s.chars().count() > maximum {
        let digits = maximum.to_string();
        let mut number = String::new();
        for (i, c) in digits.chars().enumerate() {
            if i != 0 && (digits.len() - i) % 3 == 0 {
                number.push(' ');
            }
            number.push(c);
        }
        return Err(PyValueError::new_err(format!(
            "текст страницы длиннее {number} знаков"
        )));
    }
    Ok(s)
}

#[pyfunction]
fn scan_box_rows<'py>(lines: &Value<'py>) -> PyResult<List<'py>> {
    let out = PyList::empty(lines.py());
    for line in lines.try_iter()? {
        let line = line?;
        let fields = PyList::new(lines.py(), [line.getattr("text")?])?;
        for v in line.getattr("box")?.try_iter()? {
            fields.append(v?)?;
        }
        out.append(fields)?;
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn scan_page_ref(page: &Value<'_>, has_source: bool) -> PyResult<(Option<i64>, bool)> {
    if has_source {
        return Ok((Some(page.get_item("n")?.extract::<i64>()? - 1), false));
    }
    let media = page.get_item("media_id")?;
    if media.is_none()
        && matches!(
            page.get_item("state")?.extract::<&str>()?,
            "failed" | "blank"
        )
    {
        return Ok((None, false));
    }
    Ok((None, true))
}

#[pyfunction]
pub(super) fn scan_progress(name: &str, count: usize) -> (&str, usize) {
    (
        name.rsplit_once('.').map_or(name, |(s, _)| s),
        (count / 4).max(3),
    )
}

type Attempt = (Option<String>, String, usize);
#[pyfunction]
pub(crate) fn scan_attempt(
    original: Option<String>,
    failure: &Value<'_>,
    short: bool,
    retries: usize,
    warnings: (String, String),
) -> PyResult<Option<Attempt>> {
    if failure.is_truthy()? {
        if original.as_ref().is_some_and(|s| !s.is_empty()) {
            return Ok(Some((original, warnings.0, retries)));
        }
        return Ok(Some((None, failure.str()?.extract()?, retries)));
    }
    Ok(short.then_some((original, warnings.1, retries)))
}

#[pyfunction]
pub(crate) fn scan_mcp_result<'a>(text: &'a str, maximum: usize, empty: &str) -> PyResult<&'a str> {
    if text.is_empty() {
        return Err(PyValueError::new_err(empty.to_owned()));
    }
    if text.chars().count() > maximum {
        return Err(PyValueError::new_err(
            "ответ модели обрезан — страница слишком плотная",
        ));
    }
    Ok(text)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(document_stage, m)?)?;
    m.add_function(wrap_pyfunction!(photo_reader, m)?)?;
    m.add_function(wrap_pyfunction!(scan_tiff, m)?)?;
    m.add_function(wrap_pyfunction!(scan_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(scan_edited, m)?)?;
    m.add_function(wrap_pyfunction!(scan_box_rows, m)?)?;
    m.add_function(wrap_pyfunction!(scan_page_ref, m)?)?;
    m.add_function(wrap_pyfunction!(scan_progress, m)?)?;
    m.add_function(wrap_pyfunction!(scan_attempt, m)?)?;
    m.add_function(wrap_pyfunction!(scan_mcp_result, m)?)?;
    Ok(())
}
