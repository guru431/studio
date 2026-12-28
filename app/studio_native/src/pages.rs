//! Отбор страниц и подготовка текстового слоя PDF, таблиц и вложений.
use crate::ocr::garbled_chars;
use crate::text::{lines, space, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;

#[pyfunction]
pub fn page_indices(spec: &str, count: usize) -> PyResult<Vec<usize>> {
    let mut result = vec![];
    let mut selected = HashSet::new();
    let invalid = || PyValueError::new_err("pages");
    let index = |v: &str| {
        trim(v)
            .parse::<usize>()
            .ok()
            .filter(|n| {
                let s = trim(v);
                s.len() <= 3 && !s.starts_with('+') && (1..=count).contains(n)
            })
            .ok_or_else(invalid)
    };
    for item in spec.split(',') {
        let (a, b) = item.split_once(['-', '–']).unwrap_or((item, item));
        let (a, b) = (index(a)?, index(b)?);
        if a > b {
            return Err(invalid());
        }
        result.extend((a - 1..b).filter(|n| selected.insert(*n)));
    }
    Ok(result)
}

#[pyfunction]
pub fn pdf_tables<'py>(
    pages: &Bound<'py, PyAny>,
    limit: usize,
    number: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let layers = pages
        .try_iter()?
        .map(|page| page?.extract::<(usize, Bound<'py, PyString>)>());
    pdf_rows(layers, limit, number)
}

pub(crate) fn pdf_rows<'py>(
    layers: impl Iterator<Item = PyResult<(usize, Bound<'py, PyString>)>>,
    limit: usize,
    number: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    static SEP: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?:[\s\x1c-\x1f]{2,}|\t|[\s\x1c-\x1f]*\|[\s\x1c-\x1f]*)").unwrap()
    });
    static NUM: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^[+-]?(?:0|[1-9]\d{0,13})(?:[,.]\d+)?$").unwrap());
    let py = number.py();
    let rows = PyList::empty(py);
    let mut width = 0;
    for page in layers {
        let (index, text) = page?;
        for line in lines(text.to_str()?) {
            let mut parts = SEP.split(trim(trim(line).trim_matches('|'))).peekable();
            let first = parts.next().unwrap_or_default();
            if parts.peek().is_none() {
                continue;
            }
            let row = PyList::new(py, [index])?;
            for part in std::iter::once(first).chain(parts) {
                width = width.max(row.len());
                if (width + 1) * (rows.len() + 2) > limit {
                    return Err(PyValueError::new_err("cells"));
                }
                if NUM.is_match(part) {
                    let n = number.call1((part,))?;
                    if !n.is_none() {
                        row.append(n)?;
                        continue;
                    }
                }
                row.append(part)?;
            }
            rows.append(row)?;
        }
    }
    if width > 0 {
        let header = PyList::empty(py);
        header.append("Страница")?;
        for i in 1..=width {
            header.append(i)?;
        }
        rows.insert(0, header)?;
    }
    Ok(rows)
}

#[pyfunction]
pub fn has_layer(py: Python<'_>, text: &str, minimum: usize) -> bool {
    static WATERMARK: LazyLock<Regex> = LazyLock::new(|| Regex::new("(?i)camscanner").unwrap());
    let filtered;
    let text = if WATERMARK.is_match(text) {
        filtered = lines(text)
            .filter(|line| !WATERMARK.is_match(line))
            .collect::<Vec<_>>()
            .join("\n");
        &filtered
    } else {
        text
    };
    let count = text.chars().filter(|c| !space(*c)).count();
    count >= minimum && garbled_chars(py, text) * 20 < count
}

type Scan<'py> = (Bound<'py, PyString>, bool);

#[pyfunction]
pub fn scan_pages<'py>(mut pages: Vec<Scan<'py>>) -> PyResult<Vec<Scan<'py>>> {
    let mut text = false;
    let mut scan = false;
    for (layer, wanted) in &pages {
        text |= layer.len()? > 0;
        scan |= *wanted;
    }
    if !text || scan {
        for (layer, wanted) in &mut pages {
            *wanted |= layer.len()? == 0;
        }
    }
    Ok(pages)
}

type Plan<'py> = (Option<String>, Option<Bound<'py, PyList>>);

#[pyfunction]
pub fn scan_plan<'py>(
    py: Python<'py>,
    pages: Vec<Scan<'py>>,
    maximum: usize,
) -> PyResult<Plan<'py>> {
    let waiting = pages.iter().filter(|(_, wanted)| *wanted).count();
    if waiting > maximum {
        return Err(PyValueError::new_err("pages"));
    }
    if waiting == 0 {
        let mut text = String::new();
        for (layer, _) in pages {
            if layer.len()? == 0 {
                continue;
            }
            if !text.is_empty() {
                text.push_str("\n\n");
            }
            text.push_str(layer.to_str()?);
        }
        return Ok((Some(text), None));
    }
    let out = PyList::empty(py);
    for (i, (layer, wanted)) in pages.into_iter().enumerate() {
        out.append(
            obj!(py,"n"=>i+1, "state"=>if wanted {"waiting"}else{"layer"},
            "media_id"=>py.None(),"text"=>(!wanted).then_some(layer), "detail"=>py.None()),
        )?;
    }
    Ok((None, Some(out)))
}

#[pyfunction]
pub fn scan_attachment(
    rows: &Bound<'_, PyAny>,
    marks: bool,
    limit: usize,
    cut: &str,
) -> PyResult<String> {
    let mut out = String::new();
    let mut chars = 0;
    for row in rows.try_iter()? {
        let row = row?;
        let state = row.get_item("state")?;
        let n = row.get_item("n")?;
        let detail = row.get_item("detail")?;
        let line = match state.extract::<&str>()? {
            "done" | "layer" => {
                let mut line = format!("Страница {n}\n\n");
                if let Some(text) = row.get_item("text")?.extract::<Option<&str>>()? {
                    line.push_str(text);
                }
                if marks && detail.is_truthy()? {
                    line.push_str(&format!("\n\n[проверка OCR: {detail}]"));
                }
                line
            }
            "failed" if marks => format!("[страница {n} не распознана: {detail}]"),
            _ => continue,
        };
        if !out.is_empty() {
            out.push_str("\n\n");
            chars += 2;
        }
        chars += line.chars().count();
        out.push_str(&line);
        if chars > limit {
            let keep = limit.saturating_sub(cut.chars().count());
            out.truncate(out.char_indices().nth(keep).map_or(out.len(), |(i, _)| i));
            out.extend(cut.chars().take(limit));
            break;
        }
    }
    Ok(out)
}
