//! Выбор страниц и отделение карты разметки от распознанного текста.
use crate::{ocr::unwrap_ocr, pages::page_indices, text::trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
pub fn scan_numbers(
    total: usize,
    first: Option<usize>,
    last: Option<usize>,
    selected: &str,
    tiff: bool,
    limit: usize,
) -> PyResult<Vec<usize>> {
    let invalid = || PyValueError::new_err("pages");
    if !selected.is_empty() {
        if first.is_some() || last.is_some() || selected.chars().count() > 400 {
            return Err(invalid());
        }
        let mut pages = page_indices(selected, total)?;
        if pages.len() > limit {
            return Err(invalid());
        }
        pages.sort_unstable();
        return Ok(pages.into_iter().map(|n| n + 1).collect());
    }
    if tiff || first.is_none() && last.is_none() {
        if total > limit {
            return Err(PyValueError::new_err("many"));
        }
        return Ok((1..=total).collect());
    }
    let (a, b) = (first.unwrap_or(1), last.unwrap_or(total));
    if a == 0 || a > b || b > total || b - a >= limit {
        return Err(invalid());
    }
    Ok((a..=b).collect())
}

#[pyfunction]
pub fn layout_only(py: Python<'_>, text: &str) -> PyResult<bool> {
    let text = unwrap_ocr(text, true);
    if !text.starts_with('[') || !text.contains("layout_type") {
        return Ok(false);
    }
    let keys = ["text", "content", "markdown"];
    let parsed = match crate::agent_json::decode_str(py, text) {
        Ok(v) => v,
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            return Ok(!keys.iter().any(|key| text.contains(&format!("\"{key}\""))));
        }
        Err(e) => return Err(e),
    };
    let Ok(items) = parsed.cast::<PyList>() else {
        return Ok(false);
    };
    for item in items {
        let Ok(block) = item.cast::<PyDict>() else {
            return Ok(false);
        };
        for key in keys {
            if let Some(value) = block.get_item(key)? {
                if value.is_truthy()? && !trim(&value.to_string()).is_empty() {
                    return Ok(false);
                }
            }
        }
    }
    Ok(!items.is_empty())
}

fn median(hist: &[u64]) -> usize {
    let half = hist.iter().sum::<u64>() / 2;
    let mut sum = 0;
    hist.iter()
        .position(|&n| {
            sum += n;
            sum > half
        })
        .unwrap_or(255)
}

#[pyfunction]
pub fn dark_scan(hist: Vec<u64>) -> bool {
    median(&hist) < 96
}

#[pyfunction]
pub fn scan_contrast(hist: Vec<u64>, low: i32, high: i32) -> Option<bool> {
    let mid = median(&hist) as i32;
    if mid < 96 && high - mid >= 40 {
        Some(true)
    } else if (12..155).contains(&(high - low)) {
        Some(false)
    } else {
        None
    }
}

#[pyfunction]
pub fn blank_scan(hist: Vec<u64>, threshold: f64, reduced: &Bound<'_, PyAny>) -> PyResult<bool> {
    blank_histogram(hist, threshold, || reduced.call0()?.extract())
}

pub(crate) fn blank_histogram(
    hist: Vec<u64>,
    threshold: f64,
    reduced: impl FnOnce() -> PyResult<Vec<u64>>,
) -> PyResult<bool> {
    let (mut n, mut sum, mut squares) = (0., 0., 0.);
    for (value, &count) in hist.iter().enumerate() {
        n += count as f64;
        sum += count as f64 * value as f64;
        squares += count as f64 * value as f64 * value as f64;
    }
    if n > 0. && ((squares - sum * sum / n) / n).sqrt() >= threshold {
        return Ok(false);
    }
    let mid = median(&hist);
    let contrast = reduced()?;
    Ok(contrast
        .iter()
        .enumerate()
        .filter(|(i, _)| i.abs_diff(mid) >= 12)
        .map(|(_, &v)| v)
        .sum::<u64>()
        < 8)
}
