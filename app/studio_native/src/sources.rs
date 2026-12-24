//! Текст внешней страницы и служебные блоки перевода. Сеть не используется.
use crate::phrases::compact;
use crate::text::{translation_untagged, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use regex::Regex;
use std::sync::LazyLock;

#[pyfunction]
pub fn web_table(mut rows: Vec<Vec<String>>) -> PyResult<Option<String>> {
    rows.retain(|row| !row.is_empty());
    let Some(width) = rows.iter().map(Vec::len).max() else {
        return Ok(None);
    };
    if rows.len().saturating_mul(width) > 100_000 {
        return Err(PyValueError::new_err("table"));
    }
    let mut result = String::from("\n");
    for (i, row) in rows.iter().enumerate() {
        result.push('|');
        for j in 0..width {
            result.push(' ');
            if let Some(cell) = row.get(j) {
                result.push_str(&compact(cell).replace('|', r"\|"));
            }
            result.push_str(" |");
        }
        result.push('\n');
        if i == 0 {
            result.push('|');
            for _ in 0..width {
                result.push_str(" --- |");
            }
            result.push('\n');
        }
    }
    Ok(Some(result))
}

#[pyfunction]
pub fn web_page_text(body: &str) -> String {
    body.split('\n')
        .map(compact)
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join("\n")
}

#[pyfunction]
pub fn youtube_path(
    host: &str,
    path: &str,
    query: &str,
    hosts: &Bound<'_, PyAny>,
) -> PyResult<Option<String>> {
    static PATH: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^/(?:shorts|live|embed)/([A-Za-z0-9_-]{11})/?$").unwrap());
    static SHORT: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^/([A-Za-z0-9_-]{11})/?$").unwrap());
    let pattern = if host == "youtu.be" {
        &SHORT
    } else if !hosts.contains(host)? {
        return Ok(None);
    } else if path.trim_end_matches('/') == "/watch" {
        let values = hosts
            .py()
            .import("urllib.parse")?
            .call_method1("parse_qs", (query,))?
            .cast_into::<PyDict>()?;
        let Some(v) = values.get_item("v")? else {
            return Ok(None);
        };
        let id = v.get_item(0)?.extract::<String>()?;
        return Ok((id.len() == 11
            && id
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_')))
        .then_some(id));
    } else {
        &PATH
    };
    Ok(pattern.captures(path).map(|m| m[1].to_owned()))
}

#[pyfunction]
pub fn prompt_additions(
    py: Python<'_>,
    blocks: &str,
    context: &str,
    glossary: Vec<(String, String)>,
    tone: &str,
    glossary_format: &str,
    context_format: &str,
) -> PyResult<String> {
    let mut additions = Vec::new();
    for note in [tone, blocks] {
        if !note.is_empty() {
            additions.push(note.to_owned());
        }
    }
    if !glossary.is_empty() {
        let dumps = py.import("json")?.getattr("dumps")?;
        let opts = obj!(py, "ensure_ascii" => false);
        let mut pairs = Vec::new();
        for (src, dst) in glossary {
            let pair = (
                translation_untagged(&src, true),
                translation_untagged(&dst, true),
            );
            pairs.push(dumps.call((pair,), Some(&opts))?.extract::<String>()?);
        }
        additions.push(glossary_format.replace("{pairs}", &pairs.join("\n")));
    }
    let clean = translation_untagged(context, false);
    if !trim(&clean).is_empty() {
        additions.push(context_format.replace("{context}", trim(&clean)));
    }
    Ok(additions.join("\n"))
}
