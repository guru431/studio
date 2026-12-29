//! Извлечение страниц PDF, текста Word и частей презентации без обратных вызовов на каждую страницу.
use crate::document_input::{visit_pdf_pages, zip_content};
use crate::document_worker::{document_pdf_text, document_zip_entry};
use crate::office_xml::{slide_parts, word_annotations};
use crate::page_images::pdf_has_image;
use crate::pages::{has_layer, scan_pages};
use crate::reading::word_content;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn pdf_page_layers<'py>(
    pages: &Value<'py>,
    limit: usize,
    threshold: Option<usize>,
    include_blanks: bool,
) -> PyResult<Option<List<'py>>> {
    let py = pages.py();
    let mut result = PyList::empty(py);
    let mut scans = Vec::new();
    let no_callback = py.None().into_bound(py);
    let complete = visit_pdf_pages(pages, limit, |page, text| {
        if let Some(minimum) = threshold {
            let scanned = !has_layer(py, text.to_str()?, minimum)
                && pdf_has_image(&page.call_method1("get", ("/Resources",))?, 0, &no_callback)?;
            scans.push((text.clone(), scanned));
        } else {
            result.append(text)?;
        }
        Ok(())
    })?;
    if !complete {
        return Ok(None);
    }
    if threshold.is_some() {
        if include_blanks {
            scans = scan_pages(scans)?;
        }
        result = PyList::new(py, scans)?;
    }
    Ok(Some(result))
}

#[pyfunction]
pub(super) fn document_member<'py>(
    archive: &Value<'py>,
    member: &Value<'py>,
    limit: usize,
    error: &Value<'py>,
    broken: &str,
) -> PyResult<Bound<'py, PyBytes>> {
    let Some(info) = document_zip_entry(archive, member, limit)? else {
        return Err(PyErr::from_value(error.call1((broken,))?));
    };
    let expected = info.getattr("file_size")?.extract()?;
    let stream = archive.call_method1("open", (info,))?;
    let result = zip_content(&stream, expected, limit);
    stream.call_method0("close")?;
    let Some(data) = result? else {
        return Err(PyErr::from_value(error.call1((broken,))?));
    };
    Ok(PyBytes::new(archive.py(), &data))
}

#[pyfunction]
pub(super) fn document_text<'py>(
    reader: &str,
    value: &Value<'py>,
    limit: usize,
    error: &Value<'py>,
    scan: &str,
    too_long: &str,
) -> PyResult<Value<'py>> {
    let py = value.py();
    let result = if reader == "pdf" {
        let text = document_pdf_text(value)?;
        if text.is_empty() {
            return Err(PyErr::from_value(error.call1((scan,))?));
        }
        PyString::new(py, &text).into_any()
    } else {
        py.import("unicodedata")?
            .call_method1("normalize", ("NFC", value))?
    };
    if result.len()? > limit {
        return Err(PyErr::from_value(error.call1((too_long,))?));
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn office_word<'py>(
    archive: &Value<'py>,
    detailed: bool,
    namespace: &str,
    parse: &Value<'py>,
) -> PyResult<String> {
    let read = |path: &str| parse.call1((archive.call_method1("read", (path,))?,));
    let root = read("word/document.xml")?;
    let notes = if detailed {
        word_annotations(&archive.call_method0("namelist")?, read, namespace)?
    } else {
        PyDict::new(archive.py())
    };
    word_content(&root, &notes, detailed, namespace)
}

#[pyfunction]
pub(super) fn office_slide_text<'py>(
    archive: &Value<'py>,
    detailed: bool,
    parse: &Value<'py>,
) -> PyResult<Vec<String>> {
    let read = |path: &str| parse.call1((archive.call_method1("read", (path,))?,));
    slide_parts(
        archive.py(),
        archive.call_method0("namelist")?.extract()?,
        read,
        detailed,
    )
}

#[pyfunction]
pub(super) fn office_mail_text(text: &str, files: &Value<'_>) -> PyResult<String> {
    let mut result = text.to_owned();
    for file in files.try_iter()? {
        result.push('\n');
        result.push_str(file?.get_item(0)?.extract()?);
    }
    Ok(result)
}

// Имя модуля и функции выбираются только из закрытого списка обработчиков.
#[pyfunction]
pub(super) fn document_handler(kind: &str) -> PyResult<(&'static str, &'static str)> {
    match kind {
        "text" => Ok(("documents", "extract")),
        "kb_pdf" => Ok(("documents", "pdf_page_texts")),
        "fb2" => Ok(("office_tools", "fb2_book")),
        "pdf_scan_pages" => Ok(("ocr_render", "pdf_scan_pages")),
        "pdf_layer_pages" => Ok(("ocr_render", "pdf_layer_pages")),
        "files" => Ok(("file_tools", "operation")),
        "pdf" => Ok(("pdf_tools", "apply")),
        _ => Err(PyValueError::new_err(())),
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(pdf_page_layers, m)?)?;
    m.add_function(wrap_pyfunction!(document_member, m)?)?;
    m.add_function(wrap_pyfunction!(document_text, m)?)?;
    m.add_function(wrap_pyfunction!(office_word, m)?)?;
    m.add_function(wrap_pyfunction!(office_slide_text, m)?)?;
    m.add_function(wrap_pyfunction!(office_mail_text, m)?)?;
    m.add_function(wrap_pyfunction!(document_handler, m)?)?;
    Ok(())
}
