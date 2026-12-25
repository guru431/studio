//! Пути исходников, архив загрузок и резерв на диске медиа.
use crate::schema::{at, string};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
pub fn library_path(value: &Bound<'_, PyAny>) -> bool {
    let Ok(s) = value.extract::<&str>() else {
        return false;
    };
    s.chars().count() <= 480
        && s.split('/').count() <= 12
        && s.split('/').all(|part| {
            !part.is_empty()
                && !part.starts_with('.')
                && part.len() <= 190
                && !part
                    .chars()
                    .any(|c| c.is_ascii_control() || "\\:*?\"<>|".contains(c))
        })
}

#[pyfunction]
pub fn media_targets(
    paths: Vec<String>,
    edit: &Bound<'_, PyAny>,
    audio: bool,
) -> PyResult<Vec<String>> {
    let op = at(edit, &["operation"])
        .and_then(string)
        .unwrap_or_default();
    let tracks = matches!(
        op.as_str(),
        "mix" | "replace" | "add" | "mux_subs" | "burn_subs"
    );
    let positions = at(edit, &["library_positions"]).filter(|v| v.is_truthy().unwrap_or(false));
    let mut names = vec![];
    for s in &paths {
        let parts: Vec<_> = s.split('/').filter(|p| !matches!(*p, "" | ".")).collect();
        if s.starts_with('/') || s.contains('\\') || parts.contains(&"..") {
            return Err(PyValueError::new_err("Invalid library path"));
        }
        names.push(parts);
    }
    let mut common: Option<&[&str]> = None;
    for parts in &names {
        let parent = &parts[..parts.len().saturating_sub(1)];
        common = Some(if let Some(prev) = common {
            &prev[..prev.iter().zip(parent).take_while(|(a, b)| a == b).count()]
        } else {
            parent
        });
    }
    let skip = common.unwrap_or_default().len();
    let mut out = Vec::new();
    for (i, parts) in names.iter().enumerate() {
        let base = parts.last().copied().unwrap_or_default();
        let name = if op == "join" {
            let index = match &positions {
                Some(indices) => indices
                    .get_item(i)?
                    .call_method1("__format__", ("02",))?
                    .extract::<String>()?,
                None => format!("{i:02}"),
            };
            format!("{index}-{base}")
        } else if tracks {
            format!("{}-{base}", if audio { 1 } else { i })
        } else if parts.is_empty() {
            ".".to_owned()
        } else {
            parts[skip..].join("/")
        };
        out.push(name);
    }
    Ok(out)
}

#[pyfunction]
pub fn download_profile<'py>(job: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyDict>> {
    let out = PyDict::new(job.py());
    if let Some(raw) = at(job, &["download"]).filter(|v| v.is_truthy().unwrap_or(false)) {
        for (k, v) in raw.cast::<PyDict>()?.iter() {
            if !matches!(
                k.extract::<&str>()?,
                "reuse" | "fallback_routes" | "proxy" | "cookies" | "saved_cookies"
            ) {
                out.set_item(k, v)?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn download_records<'py>(rows: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyDict>> {
    let py = rows.py();
    let mut groups = Vec::new();
    let indexes = PyDict::new(py);
    for row in rows.try_iter()? {
        let row = row?;
        let key = row.get_item(0)?;
        let i = if let Some(i) = indexes.get_item(&key)? {
            i.extract::<usize>()?
        } else {
            indexes.set_item(&key, groups.len())?;
            groups.push(Vec::new());
            groups.len() - 1
        };
        groups[i].push(row.get_item(1)?.extract::<String>()?);
    }
    let out = PyDict::new(py);
    for (key, index) in indexes.iter() {
        let records = &mut groups[index.extract::<usize>()?];
        records.sort_unstable();
        records.dedup();
        let mut text = String::new();
        for line in records {
            text.push_str(line);
            text.push('\n');
        }
        out.set_item(key, text)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn media_reserve(
    active: &Bound<'_, PyAny>,
    upload: u64,
    cookies: u64,
    reserve: u64,
) -> PyResult<u64> {
    let (mut inputs, mut working) = (0, 0);
    for item in active.try_iter()? {
        let item = item?;
        let (phase, size) = item.extract::<(&str, u64)>()?;
        match phase {
            "edit" => inputs += (2 * upload).saturating_sub(size),
            "cookies" => inputs += 2 * cookies,
            "running" => working = size,
            _ => (),
        }
    }
    Ok(inputs + reserve.saturating_sub(working))
}

#[pyfunction]
pub fn archive_limit(raw: &str, ceiling: u64) -> u64 {
    if raw.len() > 11 || !raw.bytes().all(|c| c.is_ascii_digit()) {
        return ceiling;
    }
    raw.parse::<u64>()
        .ok()
        .filter(|v| *v > 0 && *v <= ceiling)
        .unwrap_or(ceiling)
}
