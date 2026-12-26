//! Страницы заданий OCR, повторные попытки, сверка и подготовка текстового слоя.
use crate::generation::stream_json;
use crate::layout::pdf_flow;
use crate::markup::md_plain;
use crate::ocr::{ocr_warning, reconcile_ocr, visible_chars};
use crate::text::trim;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString, PyTuple};
use std::collections::{HashMap, HashSet};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Correction<'py> = (String, Value<'py>, i64);

#[pyfunction]
pub fn document_integer(text: &str, digits: usize) -> Option<u64> {
    let s = trim(text);
    if s.len() <= digits && s.bytes().all(|c| c.is_ascii_digit()) {
        s.parse().ok()
    } else {
        None
    }
}

#[pyfunction]
pub fn scan_input(files: Vec<(String, Bound<'_, PyBytes>)>) -> &'static str {
    if let [(_, data)] = files.as_slice() {
        let bytes = data.as_bytes();
        if bytes.starts_with(b"II*\x00") || bytes.starts_with(b"MM\x00*") {
            return "tiff";
        }
    }
    if files.iter().any(|(name, data)| {
        data.as_bytes().starts_with(b"%PDF-") || name.to_ascii_lowercase().ends_with(".pdf")
    }) {
        "pdf"
    } else {
        "photos"
    }
}

#[pyfunction]
pub fn scan_waiting<'py>(numbers: &Value<'py>, media: &Value<'py>) -> PyResult<Vec<Dict<'py>>> {
    let py = numbers.py();
    let mut ids = if media.is_none() {
        None
    } else {
        Some(media.try_iter()?)
    };
    let mut pages = Vec::new();
    for n in numbers.try_iter()? {
        let id = if let Some(source) = ids.as_mut() {
            let Some(id) = source.next() else {
                break;
            };
            id?
        } else {
            py.None().into_bound(py)
        };
        pages.push(obj!(py,"n"=>n?,"state"=>"waiting","media_id"=>id,"text"=>py.None()));
    }
    Ok(pages)
}

#[pyfunction]
pub fn scan_rows<'py>(
    sid: &Value<'py>,
    uid: &Value<'py>,
    pages: &Value<'py>,
) -> PyResult<(usize, Bound<'py, PyList>)> {
    let rows = PyList::empty(pages.py());
    let mut ready = 0;
    for page in pages.try_iter()? {
        let page = page?;
        let state = page.get_item("state")?;
        ready += usize::from(!state.eq("waiting")?);
        rows.append((
            sid,
            uid,
            page.get_item("n")?,
            page.call_method1("get", ("media_id",))?,
            state,
            page.call_method1("get", ("text",))?,
        ))?;
    }
    Ok((ready, rows))
}

#[pyfunction]
pub fn scan_retry(rows: &Value<'_>) -> PyResult<(Vec<usize>, usize)> {
    let mut numbers = Vec::new();
    let mut failed = 0;
    for row in rows.try_iter()? {
        let row = row?;
        numbers.push(row.get_item("n")?.extract()?);
        failed += usize::from(row.get_item("state")?.eq("failed")?);
    }
    Ok((numbers, failed))
}

#[pyfunction]
pub fn scan_repeat<'py>(rows: &Value<'py>) -> PyResult<Vec<Dict<'py>>> {
    let py = rows.py();
    let mut pages = Vec::new();
    for row in rows.try_iter()? {
        let row = row?;
        let n = row.get_item("n")?;
        pages.push(if row.get_item("state")?.eq("layer")? {
            obj!(py,"n"=>n,"state"=>"layer","media_id"=>py.None(),"text"=>row.get_item("text")?)
        }else{
            obj!(py,"n"=>n,"state"=>"waiting","media_id"=>row.get_item("media_id")?,"text"=>py.None())
        });
    }
    Ok(pages)
}

#[pyfunction]
pub fn scan_text(rows: &Value<'_>) -> PyResult<String> {
    let mut text = String::new();
    for page in rows.try_iter()? {
        let value = page?.get_item("text")?;
        if value.is_truthy()? {
            if !text.is_empty() {
                text.push_str("\n\n");
            }
            text.push_str(value.extract()?);
        }
    }
    Ok(text)
}

#[pyfunction]
pub fn scan_items<'py>(rows: &Value<'py>) -> PyResult<Vec<Dict<'py>>> {
    let py = rows.py();
    let mut pages = Vec::new();
    for row in rows.try_iter()? {
        let row = row?;
        pages.push(
            obj!(py,"n"=>row.get_item("n")?, "state"=>row.get_item("state")?,
            "text"=>row.get_item("text")?, "detail"=>row.get_item("detail")?,
            "media_id"=>row.get_item("media_id")?, "edited"=>row.get_item("edited")?.is_truthy()?),
        );
    }
    Ok(pages)
}

#[pyfunction]
pub fn scan_short(py: Python<'_>, text: &str, glyphs: usize, minimum: usize) -> PyResult<bool> {
    Ok(glyphs >= minimum && (visible_chars(py, text)? as f64) < 0.4 * glyphs as f64)
}

#[pyfunction]
pub fn scan_corrections<'py>(
    pages: &Bound<'py, PyList>,
    fresh: HashSet<i64>,
    incomplete: &Value<'py>,
    warning: &Value<'py>,
) -> PyResult<Vec<Correction<'py>>> {
    let py = pages.py();
    let mut texts = HashMap::new();
    let mut targets = Vec::new();
    for page in pages.iter() {
        let n = page.get_item("n")?.extract::<i64>()?;
        if fresh.contains(&n) {
            targets.push(n);
        } else if !page.get_item("recognized")?.is_none() {
            continue;
        }
        texts.insert(n, page.get_item("text")?.extract()?);
    }
    let mut corrected = reconcile_ocr(py, texts, targets);
    let mut result = Vec::new();
    for page in pages.iter() {
        let n = page.get_item("n")?.extract::<i64>()?;
        if let Some(text) = corrected.remove(&n) {
            let previous = page.get_item("detail")?;
            let detail = if incomplete.contains(&previous)? {
                previous
            } else if ocr_warning(py, &text) {
                warning.clone()
            } else {
                py.None().into_bound(py)
            };
            result.push((text, detail, n));
        }
    }
    Ok(result)
}

#[pyfunction]
pub fn scan_mcp_text(blocks: &Value<'_>) -> PyResult<String> {
    let mut text = String::new();
    for block in blocks.try_iter()? {
        let block = block?;
        if block.call_method1("get", ("type",))?.eq("text")? {
            let value = block.call_method1("get", ("text",))?;
            if value.is_instance_of::<PyString>() {
                text.push_str(value.extract()?);
                text.push('\n');
            }
        }
    }
    Ok(trim(&text).to_owned())
}

#[pyfunction]
pub fn scan_layer_lines<'py>(
    page: &Value<'py>,
    flow: (f64, f64, f64, f64),
) -> PyResult<Bound<'py, PyList>> {
    let py = page.py();
    if !page.get_item("state")?.eq("done")? {
        return Ok(PyList::empty(py));
    }
    if page.get_item("recognized")?.is_none() {
        let data = page.get_item("boxes")?;
        if data.is_truthy()? {
            let boxes = stream_json(py, data.extract()?)?;
            if boxes.is_truthy()? {
                let lines = PyList::empty(py);
                for line in boxes.try_iter()? {
                    let line = line?.cast_into::<PyList>()?;
                    let values = line.get_slice(1, line.len());
                    lines.append((line.get_item(0)?, PyTuple::new(py, values.iter())?))?;
                }
                return Ok(lines);
            }
        }
    }
    let text = page.get_item("text")?;
    let plain = md_plain(py, text.extract::<Option<&str>>()?.unwrap_or_default())?;
    PyList::new(py, pdf_flow(&plain, flow.0, flow.1, flow.2, flow.3))
}
