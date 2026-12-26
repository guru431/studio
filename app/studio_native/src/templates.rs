//! Поля шаблонов Word, слияние со строками таблиц и отчёты по листам книги.
use crate::analysis::describe_table;
use crate::text::{space, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
use regex::Regex;
use std::collections::{BTreeSet, HashSet};
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

static FIELD: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"\{\{[\s\x1c-\x1f]*[^{}\n]+?[\s\x1c-\x1f]*\}\}").unwrap());

fn key(field: &str) -> &str {
    trim(&field[2..field.len() - 2])
}

#[pyfunction]
pub fn merge_rows<'py>(rows: &Bound<'py, PyList>) -> PyResult<Vec<Dict<'py>>> {
    if rows.is_empty() {
        return Err(PyValueError::new_err(
            "not enough values to unpack (expected at least 1, got 0)",
        ));
    }
    let header = rows.get_item(0)?.extract::<Vec<String>>()?;
    let mut names = HashSet::new();
    if rows.len() > 1001
        || header
            .iter()
            .any(|name| name.is_empty() || !names.insert(name))
    {
        return Err(PyValueError::new_err(
            "проверьте заголовки и число строк (до 1000)",
        ));
    }
    let mut data = Vec::new();
    for row in rows.iter().skip(1) {
        let item = PyDict::new(rows.py());
        for (name, value) in header.iter().zip(row.try_iter()?) {
            item.set_item(name, value?)?;
        }
        data.push(item);
    }
    Ok(data)
}

#[pyfunction]
pub fn merge_name(i: usize, row: &Value<'_>, pattern: &str) -> PyResult<String> {
    let mut stem = String::new();
    let mut start = 0;
    for field in FIELD.find_iter(pattern) {
        stem.push_str(&pattern[start..field.start()]);
        stem.push_str(row.get_item(key(field.as_str()))?.extract()?);
        start = field.end();
    }
    stem.push_str(&pattern[start..]);
    let clean: String = stem
        .trim_matches(['.', ' '])
        .chars()
        .take(120)
        .map(|c| {
            if c <= '\x1f' || r#"<>:"/\|?*"#.contains(c) {
                '_'
            } else {
                c
            }
        })
        .collect();
    Ok(if clean.is_empty() {
        format!("{i:03}.docx")
    } else {
        format!("{clean}.docx")
    })
}

#[pyfunction]
pub fn template_edits(
    text: &str,
    fields: &Dict<'_>,
    found: &Bound<'_, PySet>,
    preview: bool,
) -> PyResult<Vec<(usize, usize, String)>> {
    let mut edits = Vec::new();
    let (mut last, mut offset) = (0, 0);
    for field in FIELD.find_iter(text) {
        let key = key(field.as_str());
        found.add(key)?;
        if !preview {
            if let Some(value) = fields.get_item(key)? {
                // run_edits принимает позиции символов, не байтов UTF-8.
                let start = offset + text[last..field.start()].chars().count();
                offset = start + field.as_str().chars().count();
                last = field.end();
                edits.push((start, offset, value.str()?.extract()?));
            }
        }
    }
    Ok(edits)
}

// Разделяем по точке с запятой только перед следующим присваиванием.
// Пробелы могут относиться к разделителю или к самому имени.
fn assignment(tail: &str) -> Option<usize> {
    let next = tail.trim_start_matches(space);
    let at = next.find([';', ':', '=', '\n'])?;
    if next.as_bytes()[at] != b'=' {
        return None;
    }
    let skip = tail.len() - next.len();
    if at > 0 {
        return Some(skip);
    }
    tail[..skip]
        .char_indices()
        .next_back()
        .filter(|(_, c)| *c != '\n')
        .map(|(i, _)| i)
}

#[pyfunction]
pub fn template_values<'py>(
    py: Python<'py>,
    text: &str,
    required: Vec<String>,
    preview: bool,
) -> PyResult<Dict<'py>> {
    let fields = PyDict::new(py);
    let mut duplicates = BTreeSet::new();
    let mut start = 0;
    for (i, c) in text.match_indices([';', '\n']).chain([(text.len(), "")]) {
        if i < start {
            continue;
        }
        let next = if c == ";" {
            let Some(skip) = assignment(&text[i + 1..]) else {
                continue;
            };
            i + 1 + skip
        } else {
            i + c.len()
        };
        let line = &text[start..i];
        start = next;
        if let Some((field, value)) = line.split_once([':', '=']) {
            if field.is_empty() {
                continue;
            }
            let key = trim(field);
            if fields.contains(key)? {
                duplicates.insert(key);
            }
            fields.set_item(key, trim(value))?;
        }
    }
    let mut missing = Vec::new();
    for key in &required {
        if !fields.as_any().call_method1("get", (key,))?.is_truthy()? {
            missing.push(key.as_str());
        }
    }
    let duplicates = duplicates.into_iter().collect::<Vec<_>>();
    if preview {
        return Ok(obj!(py,"fields"=>&required,"missing"=>missing,"duplicates"=>duplicates));
    }
    if !duplicates.is_empty() {
        return Err(PyValueError::new_err(format!(
            "повторяются поля: {}",
            duplicates.join(", ")
        )));
    }
    if !missing.is_empty() {
        return Err(PyValueError::new_err(format!(
            "заполните поля: {}",
            missing.join(", ")
        )));
    }
    Ok(fields)
}

#[pyfunction]
pub fn sheet_reports<'py>(
    data: &Value<'py>,
    maximum: usize,
    number: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = data.py();
    let reports = PyDict::new(py);
    let mut rows = data.try_iter()?;
    let mut next = rows.next().transpose()?;
    while let Some(header) = next.take() {
        let title = header.get_item(0)?;
        let columns = header.get_item(2)?.extract::<Vec<String>>()?;
        let body = PyList::empty(py);
        for row in rows.by_ref() {
            let row = row?;
            if !row.get_item(0)?.eq(&title)? {
                next = Some(row);
                break;
            }
            body.append(row.get_item(2)?)?;
        }
        if columns.len() > maximum / (body.len() + 1) {
            return Err(PyValueError::new_err("слишком большая таблица"));
        }
        for (i, row) in body.iter().take(10).enumerate() {
            if row.len()? < columns.len() {
                let padded = PyList::new(py, row.extract::<Vec<String>>()?)?;
                for _ in padded.len()..columns.len() {
                    padded.append("")?;
                }
                body.set_item(i, padded)?;
            }
        }
        reports.set_item(title, describe_table(columns, &body, number)?)?;
    }
    if reports.is_empty() {
        return Err(PyValueError::new_err("нет заполненных листов"));
    }
    Ok(obj!(py,"reports"=>reports))
}
