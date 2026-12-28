//! Входные файлы инструментов Studio, отбор форматов, слои PDF и бюджеты распаковки.
use crate::documents::plain_text;
use crate::subtitles::{millis, render_srt, subtitle_cues};
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};
type Value<'py> = Bound<'py, PyAny>;

// Не доверяем размеру в ZIP. Запрашиваем один лишний байт у границы бюджета,
// не резервируем память по заявленному объёму и проверяем длину после чтения.
#[pyfunction]
pub fn zip_content(stream: &Value<'_>, expected: usize, limit: usize) -> PyResult<Option<Vec<u8>>> {
    let read = stream.getattr("read")?;
    let mut result = Vec::new();
    loop {
        let request = 65536.min((limit - result.len()).saturating_add(1));
        let chunk = read.call1((request,))?.cast_into::<PyBytes>()?;
        let bytes = chunk.as_bytes();
        if bytes.is_empty() {
            return Ok((result.len() == expected).then_some(result));
        }
        if bytes.len() > limit - result.len() {
            return Ok(None);
        }
        result.extend_from_slice(bytes);
    }
}

#[pyfunction]
pub fn pdf_content<'py>(
    pages: &Value<'py>,
    probe: &Value<'py>,
    limit: usize,
) -> PyResult<Option<Bound<'py, PyList>>> {
    let py = pages.py();
    let result = PyList::empty(py);
    let complete = visit_pdf_pages(pages, limit, |page, text| {
        result.append(probe.call1((page, text))?)
    })?;
    Ok(complete.then_some(result))
}

pub(crate) fn visit_pdf_pages<'py>(
    pages: &Value<'py>,
    limit: usize,
    mut probe: impl FnMut(&Value<'py>, &Bound<'py, PyString>) -> PyResult<()>,
) -> PyResult<bool> {
    let py = pages.py();
    let normalize = py.import("unicodedata")?.getattr("normalize")?;
    let mut left = limit;
    for page in pages.try_iter()? {
        let page = page?;
        let raw = page.call_method0("extract_text")?;
        let text = if raw.is_truthy()? {
            normalize
                .call1(("NFC", raw))?
                .call_method0("strip")?
                .cast_into::<PyString>()?
        } else {
            PyString::new(py, "")
        };
        probe(&page, &text)?;
        let Some(remaining) = left.checked_sub(text.len()?) else {
            return Ok(false);
        };
        left = remaining;
    }
    Ok(true)
}

#[pyfunction]
pub fn djvu_pages(text: &str, count: usize) -> PyResult<Vec<&str>> {
    let mut pages: Vec<_> = text.split('\u{c}').take(502).collect();
    if pages.last().is_some_and(|s| trim(s).is_empty()) {
        pages.pop();
    }
    if pages.len() != count || pages.len() > 500 {
        return Err(PyValueError::new_err("Проверьте текстовый слой DjVu"));
    }
    Ok(pages)
}

#[pyfunction]
pub fn vtt_to_srt(text: &str, unescape: &Value<'_>) -> PyResult<String> {
    let mut result = Vec::new();
    for (a, b, _, body) in subtitle_cues(text, true, unescape)? {
        result.push((millis(&a)?, millis(&b)?, body));
    }
    if result.is_empty() {
        return Err(PyValueError::new_err("нет реплик"));
    }
    Ok(render_srt(result))
}

#[pyfunction]
pub fn joined_files(
    files: Vec<(String, Bound<'_, PyBytes>)>,
    threshold: f64,
    maximum: usize,
    unreadable: &str,
) -> PyResult<Vec<u8>> {
    if files
        .iter()
        .any(|(name, _)| !name.to_ascii_lowercase().ends_with(".txt"))
    {
        return Err(PyValueError::new_err("выберите файл TXT"));
    }
    let mut result = Vec::new();
    for (_, raw) in files {
        let text = plain_text(&raw, threshold)
            .map_err(|_| PyValueError::new_err(unreadable.to_owned()))?;
        let data = text.to_str()?.as_bytes();
        if data.len() > maximum - result.len() {
            return Err(PyValueError::new_err("готовый TXT превышает 16 МиБ"));
        }
        result.extend_from_slice(data);
    }
    Ok(result)
}

#[pyfunction]
pub fn file_source(
    action: &str,
    name: &str,
    ext: &str,
    opts: &Bound<'_, PyDict>,
    pairs: &Value<'_>,
    read_as: &Bound<'_, PyDict>,
) -> PyResult<(String, String, Option<String>)> {
    let convert = action == "convert";
    let suffix = match ext {
        ".docm" if !convert => ".docx",
        ".xlsm" if !convert => ".xlsx",
        ".htm" => ".html",
        ".vtt" => ".txt",
        ".djv" => ".djvu",
        ".azw" | ".prc" => ".mobi",
        _ => ext,
    };
    let filename = if suffix == ext {
        name.to_owned()
    } else {
        format!("source{suffix}")
    };
    if suffix == ".djvu" && action == "extract" {
        opts.set_item("djvu", true)?;
    }
    let mut target = None;
    if convert {
        let dst = opts.as_any().get_item("target")?;
        let dst = dst.extract::<&str>()?;
        if suffix == ".djvu" && dst == "pdf" {
            target = Some("djvu_layer".to_owned());
        } else if pairs.contains((suffix, format!(".{dst}")))? {
            return Ok((filename, suffix.to_owned(), None));
        }
    }
    if target.is_none() {
        let lower = name.to_ascii_lowercase();
        target = if lower.ends_with(".fb2.zip") || lower.ends_with(".fbz") {
            Some("fb2".to_owned())
        } else {
            read_as.get_item(suffix)?.map(|v| v.extract()).transpose()?
        };
    }
    Ok((filename, suffix.to_owned(), target))
}
